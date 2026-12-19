# Importer sidecar. Based on the Crafty image itself so it has exactly the
# same Java installs (8/17/21/25) that Crafty will launch servers with,
# which the Forge/NeoForge installers need. No extra pull if you already
# run Crafty.
FROM registry.gitlab.com/crafty-controller/crafty-4:latest
COPY modrinth_import.py /usr/local/bin/modrinth_import.py
ENTRYPOINT ["python3", "/usr/local/bin/modrinth_import.py"]
