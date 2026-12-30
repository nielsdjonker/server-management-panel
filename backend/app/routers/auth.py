from fastapi import APIRouter, HTTPException, Response, Depends
from pydantic import BaseModel
from ..auth import authenticate, create_token, get_current_user, save_admin, get_admin, ensure_admin, root_status, enable_root, disable_root, must_change_password, change_username, request_password_reset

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
    needs_password_change = must_change_password(admin)
    return {"token": token, "username": body.username, "needs_password_change": needs_password_change}


@router.post("/logout")
def logout(response: Response):
    response.delete_cookie("panel_token", path="/")
    return {"ok": True}


@router.get("/me")
def me(user=Depends(get_current_user)):
    admin = get_admin()
    return {"username": user, "needs_password_change": must_change_password(admin)}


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


class UsernameBody(BaseModel):
    current_password: str
    new_username: str


class ForgotBody(BaseModel):
    username: str


@router.post("/username")
def change_username_ep(body: UsernameBody, user=Depends(get_current_user)):
    try:
        new_name = change_username(body.current_password, body.new_username)
    except PermissionError as e:
        raise HTTPException(status_code=401, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"ok": True, "username": new_name, "token": create_token(new_name)}


@router.post("/forgot-password")
def forgot_password(body: ForgotBody):
    # Always answer generically (don't reveal whether the user exists).
    generated = request_password_reset(body.username)
    return {"ok": True, "generated": generated,
            "message": "If that username exists, a temporary password was written to the service log on the server. Run: sudo journalctl -u server-panel | grep 'Temporary password' — then sign in with it (you will be forced to change it)."}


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
