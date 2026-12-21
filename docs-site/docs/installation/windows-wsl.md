---
title: "Install on Windows with WSL 2"
description: "Install OpenTranscribe on Windows 10 or 11 inside WSL 2 with Docker Desktop and the standard setup script: prerequisites, NVIDIA GPU, memory settings and moving from the removed native installer."
---

On Windows, OpenTranscribe runs inside a WSL 2 Linux distribution and is installed with the same setup script as on Linux. The native Windows installer (`.exe`) was removed in 0.7.0; if you used it, read [Coming from the old Windows installer](#coming-from-the-old-windows-installer) first.

## Prerequisites

1. **Windows 11, or Windows 10 version 21H2 or newer.**
2. **WSL 2 with a Linux distribution.** In PowerShell as administrator, `wsl --install` installs WSL and Ubuntu; restart afterwards. `wsl --list --verbose` must show version 2 for your distribution, and `wsl --update` keeps WSL current. See Microsoft's [Install WSL](https://learn.microsoft.com/en-us/windows/wsl/install).
3. **Docker Desktop with the WSL 2 engine** (it needs WSL 2.1.5 or newer). Select **Settings > General > Use WSL 2 based engine**, then enable your distribution under **Settings > Resources > WSL Integration**. Use the WSL 2 engine, not Docker VMM: under Docker VMM, folders inside the distribution cannot be mounted into containers. See [Docker Desktop on WSL 2](https://docs.docker.com/desktop/features/wsl/).
4. **Docker Compose 2.24.0 or newer, `curl` and `openssl`** in the distribution. The setup script checks for them and stops if one is missing.
5. **Enough memory and disk** for your variant: see [Hardware Requirements](./hardware-requirements.md).

## Use an NVIDIA GPU

Skip this section for a CPU-only or lite install.

1. Install NVIDIA driver 570 or newer **on Windows**. Do not install any Linux NVIDIA driver inside WSL: the Windows driver is the only one needed. NVIDIA's [CUDA on WSL guide](https://docs.nvidia.com/cuda/wsl-user-guide/index.html) lists the supported cards.
2. In the distribution, `nvidia-smi` must list your card.
3. Check that a container can use the card, with the test in [GPU Setup](./gpu-setup.md#step-3-verify-docker-gpu-access) and Docker's [GPU support page](https://docs.docker.com/desktop/features/gpu/).

Do this before you run the setup script. If the script finds the card but Docker cannot use it, it says so and continues in CPU mode.

## Give WSL enough memory

By default the WSL 2 virtual machine gets half of the memory of the Windows computer. To raise the limit, create or edit `%UserProfile%\.wslconfig` in Windows, with the amount that suits your machine:

```ini
[wsl2]
memory=16GB
```

Then run `wsl --shutdown` and start Docker Desktop again. See [Advanced settings configuration in WSL](https://learn.microsoft.com/en-us/windows/wsl/wsl-config).

## Install

Open your distribution's terminal and install **in the Linux file system** (your home folder), not on a Windows drive such as `/mnt/c`:

```bash
cd ~
curl -fsSL https://raw.githubusercontent.com/attevon-llc/OpenTranscribe/master/setup-opentranscribe.sh | bash
cd opentranscribe
./opentranscribe.sh start
```

Without an NVIDIA GPU, end the second command with `| bash -s -- --cpu` (everything runs locally, far slower) or `| bash -s -- --lite` (cloud providers). The [Quick Start](../getting-started/quick-start.md) describes the variants and the prompts.

Why the Linux file system: it is [much faster](https://learn.microsoft.com/en-us/windows/wsl/filesystems), containers [receive file change events](https://docs.docker.com/desktop/features/wsl/best-practices/) from it, and Windows drives do not keep Linux file permissions by default, which the secret files rely on. A source checkout belongs there too: clone it from inside WSL, not with Git for Windows, which can give the shell scripts Windows line endings.

Open http://localhost:5173 in your Windows browser and [sign in as the first administrator](../getting-started/quick-start.md#1-sign-in-as-the-bootstrap-administrator). Docker Desktop has to be running. Manage the stack from the `opentranscribe` folder with `./opentranscribe.sh start`, `stop`, `status` and `logs`.

## If OpenSearch does not start

If its log says `max virtual memory areas vm.max_map_count [65530] is too low`, raise the value in the virtual machine Docker Desktop uses. In PowerShell, until Docker restarts:

```powershell
wsl -d docker-desktop -u root sysctl -w vm.max_map_count=262144
```

To keep it, add this to `%UserProfile%\.wslconfig` and run `wsl --shutdown`:

```ini
[wsl2]
kernelCommandLine = sysctl.vm.max_map_count=262144
```

See Elastic's [Docker production guide](https://www.elastic.co/docs/deploy-manage/deploy/self-managed/install-elasticsearch-docker-prod), which covers the same kernel setting.

## Watch folders on Windows drives

A watch folder on a Windows drive is checked on a schedule, because file change events do not cross from Windows to Linux. See [how watch sources detect files](../developer-guide/watch-sources-internals.md).

## Machines without internet

The removed installer could also install on a Windows machine with no internet access. The [offline package](./offline-installation.md) targets Linux and is not tested under WSL 2.

## Coming from the old Windows installer

:::danger Do not uninstall it to move to WSL
Uninstalling the old installation through Windows **Add or Remove Programs** deletes its Docker volumes, which hold your database and media, and its images, **without asking**. Back up first.
:::

Moving the data of an installer deployment into a WSL install is not tested. Keep the old installation until you have what you need from it.

1. In the web interface, download the recordings and transcripts you want to keep.
2. Back up while the old stack is running, with nothing uploading or processing. In PowerShell:

   ```powershell
   mkdir $HOME\opentranscribe-backup
   cd $HOME\opentranscribe-backup
   docker exec opentranscribe-postgres pg_dump -U postgres -f /tmp/opentranscribe.sql opentranscribe
   docker cp opentranscribe-postgres:/tmp/opentranscribe.sql .
   docker run --rm --volumes-from opentranscribe-minio -v "${PWD}:/backup" ubuntu tar cf /backup/media.tar /data
   Copy-Item "C:\Program Files\OpenTranscribe\.env" .\opentranscribe.env
   ```

   Change the folder in the last line if you installed elsewhere, and the database name if `.env` sets another `POSTGRES_DB`. `opentranscribe.env` holds the keys that protect stored data, so keep it private. This copy does not include the voiceprints and search index held by OpenSearch.

3. Remove the old containers and keep their data, so that the new install can use the same container names and ports. In the installation folder:

   ```powershell
   cd "C:\Program Files\OpenTranscribe"
   docker compose -f config\docker-compose.yml -f config\docker-compose.offline.yml down
   ```

   Do not add `-v`: it deletes the volumes. Do not start the old shortcut again while the WSL install runs.

4. Install as described above.

Native Windows and macOS installers are a later roadmap item. If WSL 2 does not cover your case, or you need the old data in the new install, [open an issue](https://github.com/attevon-llc/OpenTranscribe/issues) before you uninstall anything.
