import hashlib, io, json, os, sys, tempfile, unittest, zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import modrinth_import as mi  # noqa: E402


def make_mrpack(dirpath):
    """Fake .mrpack: 1 server file, 1 client-only, 1 optional; overrides layering."""
    dirpath = Path(dirpath)
    payloads = {
        "mods/shared.jar": b"shared-mod",
        "mods/client-only.jar": b"client-mod",
        "mods/optional.jar": b"optional-mod",
    }
    hashes = {}
    for rel, data in payloads.items():
        hashes[rel] = {"sha1": hashlib.sha1(data).hexdigest(),
                       "sha512": hashlib.sha512(data).hexdigest()}
    # download targets served via file:// URLs in this test
    for rel, data in payloads.items():
        p = dirpath / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def f(rel, server):
        return {"path": rel, "hashes": hashes[rel],
                "downloads": [(dirpath / rel).resolve().as_uri()],
                "env": {"client": "required", "server": server}, "fileSize": len(payloads[rel])}

    index = {
        "formatVersion": 1, "game": "minecraft", "versionId": "1.0.0-test",
        "name": "Test Pack",
        "files": [f("mods/shared.jar", "required"),
                  f("mods/client-only.jar", "unsupported"),
                  f("mods/optional.jar", "optional")],
        "dependencies": {"minecraft": "1.21.1", "fabric-loader": "0.16.9"},
    }
    mrpack = dirpath / "test.mrpack"
    with zipfile.ZipFile(mrpack, "w") as z:
        z.writestr("modrinth.index.json", json.dumps(index))
        z.writestr("overrides/config/pack.cfg", "from-overrides")
        z.writestr("overrides/config/only-overrides.txt", "x")
        z.writestr("server-overrides/config/pack.cfg", "from-server-overrides")
        z.writestr("client-overrides/config/pack.cfg", "from-client-overrides")
        z.writestr("overrides/../evil.txt", "nope")
    return mrpack


class TestParseRef(unittest.TestCase):
    def test_forms(self):
        cases = [
            ("https://modrinth.com/modpack/abc-pack", ("slug", "abc-pack", "")),
            ("https://modrinth.com/project/abc", ("slug", "abc", "")),
            ("https://modrinth.com/modpack/abc/version/1.2.3", ("slug", "abc", "1.2.3")),
            ("abc-pack@1.2.3", ("slug", "abc-pack", "1.2.3")),
            ("A1b2C3", ("slug", "A1b2C3", "")),
            ("https://modrinth.com/version/Xyz", ("version-id", "", "Xyz")),
            ("https://cdn.example.com/pack.mrpack", ("mrpack-url", "", "")),
        ]
        for text, want in cases:
            r = mi.parse_ref(text)
            self.assertEqual((r.kind, r.slug, r.version_ref), want, text)
        self.assertIsNone(mi.parse_ref("# comment"))
        self.assertIsNone(mi.parse_ref("  "))


class TestJavaMapping(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(mi.required_java_major("1.16.5"), 8)
        self.assertEqual(mi.required_java_major("1.20.1"), 17)
        self.assertEqual(mi.required_java_major("1.20.4"), 17)
        self.assertEqual(mi.required_java_major("1.20.5"), 21)
        self.assertEqual(mi.required_java_major("1.21.1"), 21)
        self.assertEqual(mi.required_java_major("26.1"), 25)


class TestBuildStaging(unittest.TestCase):
    def test_filter_overrides_and_hashes(self):
        with tempfile.TemporaryDirectory() as td:
            mrpack = make_mrpack(td)
            staging = Path(td) / "staging"
            seen = {}

            def fake_loader(staging_, deps, opts):
                seen["deps"] = deps
                (Path(staging_) / "fabric-server.jar").write_bytes(b"jar")
                return "fabric-server.jar", None

            opts = mi.Options(include_optional=True)
            setup = mi.build_staging(mrpack, staging, opts, loader_fn=fake_loader)
            self.assertEqual(setup["jarfile"], "fabric-server.jar")
            # zip-slip entry was skipped, nothing escaped the staging dir
            self.assertFalse((Path(td) / "evil.txt").exists())
            self.assertTrue((staging / "mods/shared.jar").exists())
            self.assertFalse((staging / "mods/client-only.jar").exists())
            self.assertTrue((staging / "mods/optional.jar").exists())
            # server-overrides wins over overrides; client-overrides ignored
            self.assertEqual((staging / "config/pack.cfg").read_text(), "from-server-overrides")

    def test_optional_excluded(self):
        with tempfile.TemporaryDirectory() as td:
            mrpack = make_mrpack(td)
            # strip the evil entry for this path
            idx = mi.load_index(mrpack)
            files, skipped = mi.server_files(idx, include_optional=False)
            self.assertEqual([f["path"] for f in files], ["mods/shared.jar"])
            self.assertEqual(skipped, 2)
            files, skipped = mi.server_files(idx, include_optional=True)
            self.assertEqual(len(files), 2)

    def test_safe_join_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(mi.ImportError_):
                mi.safe_join(td, "../escape.txt")
            with self.assertRaises(mi.ImportError_):
                mi.safe_join(td, "/etc/passwd")
            self.assertEqual(mi.safe_join(td, "a/b.txt"), (Path(td) / "a/b.txt").resolve())


class TestPickers(unittest.TestCase):
    def test_port_and_name(self):
        self.assertEqual(mi.pick_port({25565, 25566}), 25567)
        self.assertEqual(mi.pick_port(set(), wanted=25599), 25599)
        self.assertEqual(mi.unique_name("Pack", {"Pack", "Pack (2)"}), "Pack (3)")
        self.assertEqual(mi.sanitize_name("My Pack: ATM 10!"), "My Pack- ATM 10")


class TestProperties(unittest.TestCase):
    def test_port_forced_other_keys_kept(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "server.properties"
            p.write_text("server-port=9999\ngamemode=survival\n")
            mi.ensure_properties(td, 25570, motd="Hello")
            txt = p.read_text()
            self.assertIn("server-port=25570", txt)
            self.assertIn("gamemode=survival", txt)


if __name__ == "__main__":
    unittest.main(verbosity=2)
