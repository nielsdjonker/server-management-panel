# Crafty Modrinth importer

**Paste a Modrinth link → a ready-to-run server appears in Crafty.**

Stock Crafty cannot import `.mrpack` files directly (see Crafty's docs —
you'd normally unpack one with a third-party tool, install the loader by
hand, zip it up and fill in the import wizard). This sidecar does all of
that for you, automatically:

1. Resolves the link (project page, version page, slug, project id,
   direct `.mrpack` URL, or a local `.mrpack` file) via the Modrinth API.
2. Reads `modrinth.index.json` — that one file says how the server must be
   set up: Minecraft version, loader (Fabric/Forge/NeoForge/Quilt) and its
   version, and every file with its client/server requirements.
3. Downloads only the files the server needs (`env.server` is not
   `unsupported`; sha1/sha512 verified), then applies `overrides/` and
   `server-overrides/` exactly like a launcher would.
4. Installs the loader server itself: Fabric/Quilt launch jar, Forge /
   NeoForge installer, or the vanilla jar — unless the pack already ships
   a server launch (`server-overrides/run.sh` etc.), which is used as-is.
5. Derives the rest of the setup itself: the right Java (8/17/21/25 from
   the Minecraft version), a free port in `25500-25600`, `server.properties`,
   EULA acceptance, RAM defaults, and the correct launch command
   (`java -jar …` for Fabric/vanilla, an `@argfile` launcher for
   Forge/NeoForge so Crafty's RAM settings apply).
6. Drops the finished server zip into Crafty's import folder and registers
   it through the Crafty API. The server shows up in the panel, ready to
   press start.

## Setup (once)

Add the one service from [`compose.snippet.yml`](compose.snippet.yml) next
to your Crafty service. You need one Crafty API key:
**Crafty → your user → API keys → new key, full access** (or set
`CRAFTY_USERNAME`/`CRAFTY_PASSWORD` instead). The image is based on the
Crafty image itself, so it already has every Java Crafty ships with.

## Importing a pack (every time after that)

One line in the sidecar's environment:

```yaml
    environment:
      MODRINTH_PACKS: "https://modrinth.com/modpack/all-the-mods-10,https://modrinth.com/modpack/better-mc-fabric@3.5.0"
```

then `docker compose up -d modrinth-import`. `@version` pins a specific
pack version (version number or version id); without it the latest
version that ships a `.mrpack` is used.

Easier still, with the sidecar left running: drop a text file into
`./import/modrinth-queue/` on the host (one link per line) — the importer
picks it up, imports, and renames it to `.done.txt` (or `.failed.txt`).

Or one-off from the CLI:

```bash
docker compose run --rm modrinth-import https://modrinth.com/modpack/all-the-mods-10
```

## Options

| Env var / flag | Default | Meaning |
|---|---|---|
| `MODRINTH_PACKS` | — | comma-separated links/slugs to import on start |
| `CRAFTY_API_KEY` | — | Crafty API key (full access) |
| `CRAFTY_USERNAME` / `CRAFTY_PASSWORD` | — | alternative to an API key (login) |
| `CRAFTY_URL` | `https://app:8443` | Crafty API base (compose service name) |
| `MODRINTH_MEM_MIN` / `MODRINTH_MEM_MAX` | `2` / `6` (GiB) | RAM for imported servers |
| `MODRINTH_PORT` | `0` = auto | force the game port (25500–25600) |
| `MODRINTH_NAME` | pack name | force the Crafty server name |
| `MODRINTH_INCLUDE_OPTIONAL` | `true` | also install files marked server-`optional` |
| `MODRINTH_START` / `--start` | off | start the server right after import |
| `--zip-only` | off | only prepare the zip in `./import` (for the manual wizard) |

Every imported server carries a `.modrinth-pack.json` marker recording
exactly how it was derived (pack, version, MC, loader, Java, port), and
names/ports are auto-deconflicted against what Crafty already has.

## Notes

- **Verification:** file downloads are hash-checked against the pack
  manifest; override/zipped paths are traversal-guarded.
- **Client-only files are never installed** (`server: "unsupported"` —
  Sodium etc.). Files marked server-`optional` are installed by default;
  set `MODRINTH_INCLUDE_OPTIONAL=false` to skip them.
- Re-running with the same pack creates a new server `Pack (2)`, `(3)`, …
  — delete the old one in Crafty first if you want the plain name back.
- Server packs the author published as a plain zip (instead of `.mrpack`)
  are not auto-imported yet; a `.mrpack` version of the same pack works.
