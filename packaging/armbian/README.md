# Armbian build hook

Use a clean [Armbian build tree for Zero 2W](https://armbian.com/boards/orangepizero2w).
The userpatches archive contains the installer and hook. It is not a flashable disk image.
Verify its SHA-256, then unpack it at the root of a fresh build tree. Do not copy
a development checkout containing keystores, build directories or local configuration.

1. Point PATCHES to the absolute archive path and verify it from its directory.

   ```bash
   (cd "$(dirname "$PATCHES")" && sha256sum -c "$(basename "$PATCHES").sha256")
   ```

2. From the clean Armbian build root, stage only verified release files.

   ```bash
   tar -xf "$PATCHES" --keep-old-files
   bash userpatches/overlay/OrangePlay/install.sh --offline --check
   ```

3. Build the image as usual (Trixie, `orangepizero2w`):

   ```bash
   ./compile.sh build BOARD=orangepizero2w BRANCH=current RELEASE=trixie BUILD_MINIMAL=yes
   ```

The hook runs `install.sh --offline` inside the chroot. It installs packages and
enables the units, creates the lingering `vega` user, and leaves the service
stopped. On the first boot systemd-logind starts the user manager and Vega comes
up without SSH.

The offline hook never opens the interactive menu. To override the default
selection, add `export VEGA_MODULES=bluetooth,mdns,oled` before the installer
call in the hook. Check the same selection first with
`bash userpatches/overlay/OrangePlay/install.sh --offline --check --modules=bluetooth,mdns,oled`.
Use `core` for the base player or `all` for all optional modules.

If the build environment has no network and you preinstall the Debian packages
in the image, set `VEGA_SKIP_APT=1` before calling the hook.

Notes:

- The hook needs the package repositories available inside the chroot for the
  default `install.sh` path. Armbian's build framework normally provides this.
- Do not run `systemctl start` inside the image build; systemd is not PID 1 in
  the chroot.
- Settings, queue and Bluetooth pairings live in `/var/lib/vega` and
  `/var/lib/bluetooth`; a rebuilt image starts clean unless you preserve them.
