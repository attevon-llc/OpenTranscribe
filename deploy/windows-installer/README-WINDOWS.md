# OpenTranscribe Windows Installer

This package installs OpenTranscribe on Windows with Docker Desktop. It works fully offline: the
Docker images and the AI models are inside it.

## Before you install

- Windows 10 or 11 Pro, Enterprise or Education, with Docker Desktop (Linux containers) and WSL 2.
- 16 GB RAM (32 GB recommended), 100 GB free disk, 4 CPU cores (8 recommended).
- Optional NVIDIA GPU with driver 527.41 or newer and CUDA support enabled in Docker Desktop.

Open PowerShell as Administrator and run `.\check-prerequisites.ps1` to check all of this.

## Install

1. Double-click the generated `.exe` and follow the wizard.
2. The installer checks Docker Desktop, WSL 2, memory, disk and GPU first, and stops with fix
   instructions if something is missing.
3. It then loads the Docker images, writes the configuration, starts the services and opens the
   application in your browser.

The full build steps (Inno Setup) are in `INSTALL-WINDOWS.md` and the
[Offline installation guide](https://docs.opentranscribe.app/docs/installation/offline-installation).

## After installation

| What | Address |
|---|---|
| Web interface | <http://localhost:5173> |
| API documentation | <http://localhost:5174/api/docs> |
| Task monitor (Flower) | <http://localhost:5175> |
| MinIO console | <http://localhost:5179> |

Models live under `models/` in the installation directory; the engine's sets are in
`models/engine/` (several GB, no account or token needed).

## Troubleshooting

- **Images do not load:** Docker Desktop must be running, with 40 GB or more free, and the
  files must not have been corrupted in transfer (check the checksums).
- **Services do not start:** Docker Desktop must be in Linux containers mode and `wsl --list --verbose`
  must show WSL 2. Logs: `docker compose -f config\docker-compose.yml -f config\docker-compose.offline.yml logs`.
- **GPU not detected:** run `nvidia-smi` in PowerShell, enable CUDA in Docker Desktop (Settings,
  Resources, WSL Integration) and restart it.
- **Port in use:** change the port in the `.env` file before running the installer.

## Uninstall

Run `uninstall_opentranscribe.bat` from the installation directory, or use "Add or Remove
Programs". It stops the containers, removes the images, volumes and configuration, and asks before
removing your data.

## Support

Issues and questions: <https://github.com/attevon-llc/OpenTranscribe/issues>.
