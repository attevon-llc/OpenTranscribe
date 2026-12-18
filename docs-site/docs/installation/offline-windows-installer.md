---
title: "Windows installer package"
description: "Build and run the OpenTranscribe Windows installer package for a machine with Docker Desktop: prerequisites, the build script, the prerequisite check, Inno Setup and uninstalling."
---

Part of [Offline / airgapped installation](./offline-installation.md). The package contains everything needed to install OpenTranscribe on a Windows system with Docker Desktop.

## Prerequisites

1. Windows 10 or 11 Pro, Enterprise or Education (Home needs extra WSL 2 setup).
2. Docker Desktop for Windows, installed and running.
3. WSL 2 enabled (Docker Desktop requires it).
4. Optional but recommended: an NVIDIA GPU with drivers 527.41 or newer (the Windows counterpart of Linux 525.60.13 for CUDA 12) and GPU support enabled in Docker Desktop.
5. At least 16 GB RAM (32 GB recommended), 100 GB free disk and 4 CPU cores (8 recommended).

## Steps

### 1. Build the package on Linux

```bash
./scripts/build/build-windows-installer.sh
```

This creates `windows-installer-build/opentranscribe-windows-v[VERSION]/`.

### 2. Transfer it to Windows

Copy the whole folder by USB drive (exFAT or NTFS, not FAT32), network share or cloud storage.

### 3. Check the prerequisites

In PowerShell as Administrator:

```powershell
.\check-prerequisites.ps1
```

It checks Docker Desktop, WSL 2, the NVIDIA driver, disk space and memory, and prints how to fix anything missing.

### 4. Compile the installer

Install [Inno Setup](https://jrsoftware.org/isdl.php) if needed, open `installer.iss` in the Inno Setup Compiler and choose Build > Compile. The installer executable appears in the output directory.

### 5. Run the installer

Double-click the generated `.exe` and follow the wizard. A prerequisite check runs first (Docker Desktop running, WSL 2, RAM, disk, CPU, GPU) and the installation stops with fix instructions if it fails. Otherwise the installer loads the Docker images, configures the environment, starts the services and opens the application in your browser.

## Model cache

Models live under `models/` in the installation directory:

- `models/engine/` holds the engine's verified model sets (transcription, speaker detection, embeddings, redaction). They are ungated: no Hugging Face account or token.
- `models/nltk_data/` holds the natural-language data.

The total is several GB, dominated by the engine's sets.

## Uninstalling

Run `uninstall_opentranscribe.bat` from the installation directory, or use Windows Add or Remove Programs. It stops the containers, removes the Docker images and volumes, deletes the configuration files and, after a prompt, the data directories.
