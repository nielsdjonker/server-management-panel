from fastapi import APIRouter, HTTPException, Response, Depends
from pydantic import BaseModel
from ..auth import authenticate, create_token, get_current_user, save_admin, get_admin, ensure_admin, root_status, enable_root, disable_root

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginBody(BaseModel):
    username: str
    password: str


class PasswordBody(BaseModel):
    old_password: str
    new_password: str


@router.post("/login")
def login(body: LoginBody, response: Response):
    ensure_admin()
    if not authenticate(body.username, body.password):
        raise HTTPException(status_code=401, detail="Invalid username or password")
    token = create_token(body.username)
    # also set cookie for convenience
    response.set_cookie("panel_token", token, httponly=True, samesite="lax", path="/")
    admin = get_admin()
    needs_password_change = False
    # default password is 'admin' on fresh install
    # we detect by checking if it verifies against 'admin'
    from ..auth import verify_password
    if admin and verify_password("admin", admin["password_hash"]):
        needs_password_change = True
    return {"token": token, "username": body.username, "needs_password_change": needs_password_change}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("panel_token", path="/")
    return {"ok": True}


@router.get("/me")
def me(user=Depends(get_current_user)):
    admin = get_admin()
    needs_password_change = False
    if admin:
        from ..auth import verify_password
        needs_password_change = verify_password("admin", admin["password_hash"])
    return {"username": user, "needs_password_change": needs_password_change}


class RootEnableBody(BaseModel):
    password: str


@router.get("/root-status")
def get_root_status(user=Depends(get_current_user)):
    return root_status()


@router.post("/root-enable")
def post_root_enable(body: RootEnableBody, user=Depends(get_current_user)):
    if not enable_root(body.password):
        raise HTTPException(status_code=401, detail="Incorrect server (sudo) password")
    return root_status()


@router.post("/root-disable")
def post_root_disable(user=Depends(get_current_user)):
    disable_root()
    return root_status()


@router.post("/change-password")
def change_password(body: PasswordBody, user=Depends(get_current_user)):
    admin = get_admin()
    if not admin:
        raise HTTPException(status_code=400, detail="No admin configured")
    from ..auth import verify_password
    if not verify_password(body.old_password, admin["password_hash"]):
        raise HTTPException(status_code=400, detail="Old password is incorrect")
    if len(body.new_password) < 6:
        raise HTTPException(status_code=400, detail="New password must be at least 6 characters")
    save_admin(admin["username"], body.new_password)
    return {"ok": True}
