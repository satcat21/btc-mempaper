# mempaper Maintenance Guide

Developer and admin reference for system maintenance, Python version management, and the SSH login overview.

---

## Safe `apt upgrade` on a deployed device

`install.sh` holds the Python default metapackages to protect the virtual environment:

```bash
sudo apt-mark hold python3 python3-dev python3-venv
```

### What is held and why

| Package | Held | Reason |
|---------|------|--------|
| `python3` | ✅ yes | Controls which Python minor is the system default. Upgrading it (e.g. 3.13 → 3.14) orphans the `.venv` whose symlinks still point to the old binary. |
| `python3-dev` | ✅ yes | C extension headers tied to the minor version. |
| `python3-venv` | ✅ yes | Metapackage that follows `python3`. |
| `python3.13` | ❌ no | The version-specific package. Security patches within the same minor flow freely. |

### What is safe to upgrade freely

- Security patches for the current Python minor (`python3.13`, `python3.13-minimal`, …)
- Anything in `apt-requirements.txt` declared **without** a version — system libs,
  networking tools, git, curl
- Kernel, openssh, systemd, and all other non-Python packages

Entries in `apt-requirements.txt` that carry a `=version` are the exception: the
install wrapper `apt-mark hold`s them, so `apt upgrade` cannot move them and they
stop receiving Debian's security updates until the pin is bumped — which happens
when a new release ships, see
[Bumping pinned versions for a release](#bumping-pinned-versions-for-a-release).

```bash
# Safe — security patches within the held minor still install
sudo apt update && sudo apt upgrade -y
```

The `python3` hold blocks the metapackage from switching to a new minor. Individual `python3.13` security updates are not blocked.

### Swap is only on while something is building

The disk-backed swap file exists for source builds: on a 512 MB Pi Zero a pip
build of Pillow or cryptography is killed for memory without it. It is not for
running the dashboard, where it only wears the SD card, so it is registered
`noauto` in `/etc/fstab` and nothing mounts it at boot.

`/usr/local/bin/mempaper-swap` switches it on for the length of the work that
needs it and off again afterwards. Holders are counted, so a build and an apt
step running together each keep their own hold and neither release switches the
file off under the other.

| Holder | Taken by |
|---|---|
| `build` | `mempaper-build.service`, for queued source builds |
| `apt` | each `mempaper-apt@<step>.service`, for the duration of a step |
| `pip` | a pip install mempaper runs itself: software update, auto-update, startup dependency check, Pillow rebuild |

```bash
/usr/local/bin/mempaper-swap status     # off, or on with the current holders
swapon --show                           # zram stays on; /swapfile only during work
sudo /usr/local/bin/mempaper-swap settle  # switch off if nothing holds it
```

zram is untouched. It is compressed pages in RAM, costs the card nothing, and
stays available at all times.

Switching off is skipped when what is currently in swap would not fit back into
free RAM — `swap left on: N MB in use, only M MB free to take it back`. The next
release tries again. `vm.swappiness` stays at 1, so even while the file is on it
takes only genuine pressure, and the build unit raises it to 60 for a build.

### How mempaper runs apt

The web updater, automatic updates and the startup dependency check never run apt
themselves. Each step — `update`, `upgrade`, `full-upgrade`, `autoremove`,
`reconcile` — runs in its own systemd unit, `mempaper-apt@<step>.service`, so a
restart of `mempaper.service` or a replaced gunicorn worker cannot kill dpkg
mid-transaction. Before every step the runner checks for an interrupted dpkg and
runs `dpkg --configure -a` if it finds one, so a device no longer needs SSH to
recover from a power cut during an upgrade.

```bash
systemctl list-units 'mempaper-apt@*'          # what is running now
cat /run/mempaper-apt/upgrade.log              # output of the last upgrade step
cat /run/mempaper-apt/upgrade.status           # waiting, running or exit=N
journalctl -u 'mempaper-apt@*' --since today   # start and stop of each step
```

Closing the browser or restarting mempaper while a step runs is safe: the step
finishes, and the next update that starts the same step follows it instead of
starting a second one. The units come with `install_permissions.sh`; a device
without them falls back to running apt directly, as before.

---

## Bumping pinned versions for a release

Nothing here concerns the people running mempaper. A release ships the pins it
was tested with, and installing or updating applies them — no steps, no choices.
The work is the maintainer's, once per release: since a pinned package no longer
receives Debian's security updates, **the pins are only as current as the last
time someone bumped them.** That is the job this section describes.

> **Pin as little as possible.** `apt-requirements.txt` pins only `python3-dev`,
> which keeps the Python minor version the venv is built against. Everything else
> floats: trixie is a stable release, so a floating package only moves for
> security and bug fixes. The archive also drops a pinned version as soon as a
> newer one replaces it, so every extra pin goes stale on its own. Promoting the
> device report below re-pins *every* package, so restore the floating lines
> afterwards.
>
> `tools/check_apt_pins.py` checks the pins against the archive from any machine
> (`--suggest` prints the current versions, `--write` applies them), and the
> *Check apt pins* GitHub workflow runs it weekly and opens an issue when a pin
> has gone stale.

Do not hand-edit the versions. Every device can write down what actually resolved
on it, and promoting that file is the whole workflow. Run this on a **Trixie test
device**, from the repo checkout, and take the steps in order.

### The one trap

The startup dependency check reconciles drift: on service start it compares the
declared pins against dpkg and, finding a package above its pin, runs the install
wrapper — which **downgrades it back**, `--allow-downgrades` and all. So you
cannot simply `apt-mark unhold`, upgrade, and restart to test; the app undoes the
upgrade as it boots. Release the pins in the *declaration* first and everything
else follows without a fight.

### Step 1 — Let the packages float

```bash
cd ~/btc-mempaper
sudo systemctl stop mempaper.service
git stash list >/dev/null && git status --short apt-requirements.txt   # start clean

# Strip '=version' from package lines only. Comments, the '# pins-for:' line and
# trailing inline comments are left alone.
sed -i 's/^\([A-Za-z0-9][A-Za-z0-9+.-]*\)=[^[:space:]#]*/\1/' apt-requirements.txt

# Releases every hold, because nothing declares a version any more.
sudo /usr/local/bin/mempaper-apt-install        # prints "🔓 No longer kept at a fixed version: …"
apt-mark showhold                               # expect only python3/-dev/-venv
```

`python3`, `python3-dev` and `python3-venv` stay held on purpose — they pin the
Python minor the `.venv` was built against. Moving those is a Python upgrade, a
different job with its own section below.

### Step 2 — Upgrade

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt autoremove -y
```

### Step 3 — Upgrade the Python side

```bash
.venv/bin/pip list --outdated                   # what could move, and to where
```

Then bump deliberately rather than wholesale — `pip install -U -r requirements.txt`
does nothing while the file is pinned, and stripping every `==` at once makes a
failure hard to attribute:

```bash
.venv/bin/pip install -U flask werkzeug requests        # a few at a time
```

Two packages need care on a **Pi Zero 1 WH (ARMv6)**, where piwheels' builds are
compiled for ARMv7+ and crash with SIGILL:

```bash
.venv/bin/pip install --no-binary :all: pillow==<new>   # must be built from source
.venv/bin/pip install --no-binary :all: gevent==<new>   # same
```

Allow 20–40 minutes each on that hardware. If you are testing on a Pi 3/4/5, a
wheel is fine there but says nothing about ARMv6 — check `README.md` before
shipping a Pillow or gevent bump.

### Step 4 — Test

```bash
sudo systemctl start mempaper.service
systemctl is-active mempaper.service
```

The native extensions are what package upgrades actually break, so test those
directly rather than trusting a clean start:

```bash
.venv/bin/python -c "import gevent.ssl; print('gevent ok')"
.venv/bin/python -c "from PIL import Image; import io; b=io.BytesIO(); Image.new('RGB',(1,1)).save(b,'WEBP'); print('pillow webp ok')"
.venv/bin/python -c "import cryptography, babel; print('imports ok')"

curl -fsS -o /dev/null -w 'HTTP %{http_code}\n' http://localhost:5000/
journalctl -u mempaper.service --since "5 min ago" -p warning --no-pager
```

A SIGILL shows up as the interpreter dying with no traceback — that is the ARMv6
wheel problem, not a bad version. Then confirm the part no command can check:
**watch the e-ink actually refresh**, and load the config UI.

### Step 5 — Promote what the device resolved to

On the device whose resolved set you want to promote:

```bash
.venv/bin/python -c "from utils.installed_report import write_installed_reports; write_installed_reports('.', log=print)"
```

That writes both files, each a copy of its source with the resolved version filled
in on every package line — comments, ordering and blank lines carried across
untouched, so promoting one reviews as a diff of versions rather than reading as a
new document. Promoting is idempotent; the generated header does not stack.

```bash
cp cache/currently_installed_apt-requirements.txt apt-requirements.txt
cp cache/currently_installed_requirements.txt    requirements.txt
git diff        # reads as: which versions moved
```

> **This pins everything installed, including packages you deliberately left
> floating.** The report describes what is on the device, so a bare `imagemagick`
> comes back as `imagemagick=8:7.1.1.43…`. If you keep intentional floats, restore
> them after promoting — `git diff` shows exactly which lines gained a version
> that had none before.

### Step 5b — Check every pin installs as a wheel

A pinned version that has no usable wheel for the target device is not a slower
install, it is a different one: pip falls back to building from source, and numpy
on a Pi Zero takes most of a night. Worse, a wheel can be *named* for a platform
it cannot run on — piwheels builds on ARMv8 hardware and publishes the result
under `linux_armv6l` and `linux_armv7l` filenames, which is why numpy has shipped
ARMv8 code under an ARMv6 name since 2.2.6. The filename cannot answer this.

`tools/check_wheels.py` reads the wheel a device would actually download and
looks at `Tag_CPU_arch` in its `.ARM.attributes` section — the architecture the
compiler was targeting. Run it from a workstation before publishing; it needs no
Pi and installs nothing.

```bash
python tools/check_wheels.py --platform linux_armv6l --python cp313 --arm-level 6 --suggest
```

```
cryptography           51.0.1       OK       ARMv6
<package>              <version>    BUILDS   no wheel published for this platform; newest safe: <version>
```

`--suggest` names the newest published version that would install as a wheel, so
a package reported as `BUILDS` comes with its own answer. The exit status is
non-zero when anything would compile, which makes it usable as a release gate.

Run it once per platform you support. The oldest hardware decides the pins:

```bash
for plat in linux_armv6l linux_armv7l; do
    python tools/check_wheels.py --platform "$plat" --python cp313 --suggest
done
```

**A `BUILDS` verdict is not automatically a blocker.** Some packages publish no
ARM wheels at all and compile in a minute or two; that is fine. What matters is
that nothing large is in the list, and that the choice was made deliberately
rather than discovered by a user whose device spent the night compiling.

On the device itself, the same question is answered against what is installed
rather than what is published:

```bash
.venv/bin/python -m utils.wheel_platform
```

That names the file and the architecture, so a finding can be checked with
`readelf -A` rather than taken on trust. Anything it reports was built for a
newer CPU than the device implements — it may run for months before reaching such
an instruction, and then dies with SIGILL and no traceback. The device records
the finding and waits; the rebuild is started from **Updates** in the config page,
never on its own.

### Step 6 — Commit

```bash
git checkout -b chore/bump-pins
git add apt-requirements.txt requirements.txt
git commit
```

Check before you do:

- **The `# pins-for:` line** must name the suite the test device was running. It
  scopes every pin below it; a device on another suite ignores them and installs
  floating (see the header of `apt-requirements.txt`).
- **`python3-dev`** must not have moved unless you intended a Python upgrade.
- The pins now name versions **currently in the archive**. A pin Debian later
  supersedes still installs until it is removed from the mirror, at which point
  the wrapper reports it and leaves the package floating rather than holding it at
  the wrong version. That is a signal to bump, not a breakage.

---

## Python version upgrade path (developer workflow)

When a new Python minor (e.g. 3.14) is packaged for Raspberry Pi OS, follow this process before shipping it to devices.

### Step 1 — Test on Pi Zero 1 WH hardware

On a Pi Zero 1 WH running the new OS version:

```bash
sudo apt-mark unhold python3 python3-dev python3-venv
sudo apt update && sudo apt upgrade python3 python3-dev python3-venv -y
python3 --version   # confirm new minor
```

Then verify:
- `gevent` C extension works: `python3 -c "import gevent.ssl; print('ok')"` — if SIGILL, a source rebuild is needed
- Pillow WebP works: `python3 -c "from PIL import Image; import io; b=io.BytesIO(); Image.new('RGB',(1,1)).save(b,'WEBP'); print('ok')"` — if SIGILL, libwebp source build needed
- Full install: delete `.venv`, re-run install.sh, confirm the service starts correctly

### Step 2 — Update the version spec file

Edit `tools/python_version` and bump the entry for the relevant OS codename:

```
# before
trixie=13

# after
trixie=14
```

Then commit:

```bash
git commit tools/python_version -m "feat(trixie): require Python 3.14"
```

`tools/python_version` is a git-managed spec file mapping Raspberry Pi OS codenames to the minimum required Python minor. The web UI update flow detects the current OS via `/etc/os-release`, looks up its entry, and only triggers an upgrade when `current_minor < required_minor`. Devices already on a newer minor are not affected.

```
bookworm=11
trixie=13
```

> **Current entries:** Bookworm (Python 3.11 minimum) and Trixie (Python 3.13 minimum).
> A Trixie device running 3.13 passes (13 ≥ 13). A Bookworm device running 3.11 passes (11 ≥ 11).
> Only if a future release sets `bookworm=12` would Bookworm devices see an upgrade prompt.
>
> The `bookworm` entry is kept so that a device still on Bookworm is not told to
> rebuild its interpreter, **not** as a support claim — Trixie is the only tested
> OS, and `apt-requirements.txt` pins versions that exist only in its archive.
> Leave the entry alone rather than deleting it: removing a codename makes the
> lookup find nothing, which is also treated as "no upgrade needed", but it stops
> recording what that OS was known to ship.

To **add a new OS** (e.g. Forky/Debian 14): add `forky=14` to the file and push. Devices on that OS will auto-upgrade Python when they pull the update.

### Step 3 — Push a release

Tag and push normally, with a **signed** tag (`git tag -s`) named `vX.Y.Z`. Devices
refuse the root helper files of a release without a valid signature; see
[Root runs only its own files](SECURITY_GUIDE.md#root-runs-only-its-own-files).
A script that root runs must be listed in `tools/root_files.txt`.

When users update via the web UI:

1. The update flow reads `tools/python_version` and detects a mismatch with the running interpreter
2. Runs `sudo /usr/local/bin/mempaper-upgrade-python` (a scoped wrapper installed by `install_permissions.sh`)
3. Output streams live to the update log in the web UI
4. After the Python upgrade completes (including ARMv6 source builds if needed), the normal pip install and service restart follow
5. The whole flow is hands-free — no SSH required

On Pi Zero 1 WH the ARMv6 source builds for `gevent` and `Pillow` take 20–30 minutes. The web UI shows live progress.

### Manual upgrade via SSH

If the web UI upgrade fails or you prefer to run it manually:

```bash
sudo bash /home/mempaper/btc-mempaper/tools/upgrade_python.sh
```

Flags:
- `--force` — skip the interactive confirmation prompt
- `--no-restart` — skip the service restart at the end (the web update flow uses this)
