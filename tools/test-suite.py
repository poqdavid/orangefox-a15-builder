#!/usr/bin/env python3
"""Run OrangeFox's test suite on the Galaxy A15 and package the logs.

OrangeFox rejects a maintainer application without a separate recovery log
for every operation, and "it works" does not count as proof. This walks a
tester through the tests over adb:

  - every test starts with a fresh boot of the recovery, so its log holds
    that one operation, the build it ran on and the installed ROM
  - after each test it checks that the log really shows the operation
    finishing, while it can still be repeated
  - serial numbers and personal file names are removed from the logs, since
    they end up on OrangeFox's Discord

It only needs this file, Python 3.8 or newer and adb, on Linux, macOS or
Windows.

usage:
  test-suite.py list                      show the tests and what is done
  test-suite.py run                       run every test not done yet
  test-suite.py run backup restore        run (or repeat) only these
  test-suite.py pack a.zip b.zip          merge testers' results into one
                                          application package (maintainer)
"""

import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

# Where the a15 tree keeps OrangeFox's files (FOX_SETTINGS_ROOT_DIRECTORY and
# FOX_MISCELLANEOUS_ROOT_DIRECTORY in vendorsetup.sh)
FOX_LOGS = "/cache/Fox/logs"
TORCH = "/sys/class/camera/flash/rear_flash"
PHONE_DIR = "/sdcard/OFoxTest"

FIRST, SECOND = "recovery-1-before-reboot.log", "recovery-2-after-reboot.log"
# OrangeFox also saves its settings at every boot, so a save only counts
# after the page that changed them
SAVED = r".*?Saved settings file values to"
LOADED = r"InfoManager loading from '[^']*\.foxs'"

# A drive with a partition table is mounted at /usb_otg-1, not at /usb_otg
OTG = r"/usb_otg(?:-\d+)?"

# What each operation looks like in the log. Used to spot a log that holds
# more than one, which breaks the "separate log for each operation" rule.
OPERATIONS = {
    "zip": ("a zip install", r"Installing ZIP file '"),
    "image": ("an image flash", r"\[IMAGE FLASH STARTED\]"),
    "backup": ("a backup", r"\[BACKUP STARTED\]"),
    "restore": ("a restore", r"\[RESTORE STARTED\]"),
}


class Test:
    def __init__(self, name, title, wiki, steps, proof, op=None, after=None, cleanup=None,
                 collect="log", locked=False, extra=None):
        self.name = name
        self.title = title
        self.wiki = wiki          # the item in OrangeFox's own list
        self.steps = steps
        self.proof = proof        # [(file, regex, what it shows)]
        self.op = op              # the one operation its log may hold
        self.after = after        # steps after a reboot, for "is it kept" tests
        self.cleanup = cleanup
        self.collect = collect
        self.locked = locked      # the recovery asks for a password at boot
        self.extra = extra        # a check that takes more than a regex


def read(path):
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace").replace("\r\n", "\n")
    except OSError:
        return ""


def same_brightness(folder):
    """OrangeFox logs every brightness it sets, also the saved one at boot, so
    this setting can be followed across the reboot in the logs."""
    level = r"Setting brightness control to (\d+)"
    changed = [m for page in re.findall(r"Set page: 'ext_screen'(.*?)(?=Set page:|\Z)",
                                        read(os.path.join(folder, FIRST)), re.S)
               for m in re.findall(level, page)]
    loaded = re.search(LOADED + r".*?" + level, read(os.path.join(folder, SECOND)), re.S)
    if not changed:
        return [(False, "the brightness was changed in the screen settings")]
    if not loaded:
        return [(False, "OrangeFox set the brightness again after the reboot")]
    return [(changed[-1] == loaded.group(1),
             f"the brightness is the same after the reboot (set {changed[-1]}, loaded {loaded.group(1)})")]


def unreadable_names(folder):
    if "Decryption has probably failed!" not in read(os.path.join(folder, "recovery.log")):
        return []
    return [(None, "the log also says 'Decryption has probably failed!'. OrangeFox prints that when it cannot "
                   "read some file names, such as emoji in Android/data. A log from a phone without such files "
                   "looks better")]


TESTS = [
    Test("orangefox-zip", "Flash the OrangeFox zip", "Installing .zip files",
         ["Flash {zip} in OrangeFox.",
          "The phone reboots into OrangeFox by itself. Wait until it is back."],
         [("install.log", r"Installing ZIP file '[^'\n]*OrangeFox-[^'\n]*\.zip'",
           "the OrangeFox zip was installed"),
          ("install.log", r"- Flashing OrangeFox recovery\.\.\.\s+- Succeeded\.",
           "its recovery image was flashed"),
          ("post-install.log", r"Fresh OrangeFox installation",
           "OrangeFox started after the install")],
         collect="install"),
    Test("zip", "Flash another zip", "Installing .zip files",
         ["Flash a zip you trust and would use anyway. A ROM is best, otherwise a kernel,",
          "Magisk or a module.",
          "Leave any reboot after the install off: the log is lost when the phone reboots."],
         [("recovery.log", r"Installing ZIP file '(?![^'\n]*OrangeFox-)[^'\n]+'",
           "a zip was installed"),
          ("recovery.log", r"operation_start: 'Flashing'(?:(?!operation_end).)*operation_end - status=0\b",
           "the install ended without an error")],
         op="zip"),
    Test("image", "Flash an image", "Installing .img files",
         ["Flash {img} to the Recovery partition.",
          "It is the recovery you are running, so nothing changes on the phone.",
          "Do not reboot afterwards."],
         [("recovery.log", r"\[IMAGE FLASH COMPLETED\]", "the image flash completed")],
         op="image"),
    Test("backup", "Backup to internal storage", "Backup",
         ["Back up Boot to internal storage. Other partitions are welcome too.",
          "Keep the backup, the next test restores it."],
         [("recovery.log", r"\* Backup Folder: /(data/media|sdcard/)", "it went to internal storage"),
          ("recovery.log", r"\[BACKUP COMPLETED IN", "the backup completed")],
         op="backup"),
    Test("restore", "Restore", "Restore",
         ["Restore Boot from the backup you just made. Only Boot: restoring Data replaces",
          "everything on the phone."],
         [("recovery.log", r"\[RESTORE COMPLETED IN", "the restore completed")],
         op="restore"),
    Test("sdcard-read", "Read a MicroSD card", "External SD card / OTG can be read",
         ["Put a MicroSD card in the phone.",
          "In Files, open the card and copy a small file from it to " + PHONE_DIR + "."],
         [("recovery.log|mounts.txt", r"\bcp\b[^\n]*/sdcard1/|^\S+ /sdcard1 ",
           "the card was mounted or a file was copied from it")],
         collect="sdcard"),
    Test("sdcard-backup", "Backup to MicroSD", "Backup to external SD card / OTG",
         ["Choose the MicroSD card as the storage for the backup and back up Boot to it."],
         [("recovery.log", r"\* Backup Folder: /sdcard1/", "it went to the MicroSD card"),
          ("recovery.log", r"\[BACKUP COMPLETED IN", "the backup completed")],
         op="backup", collect="sdcard"),
    Test("otg-read", "Read a USB drive (OTG)", "External SD card / OTG can be read",
         ["Unplug the phone from the PC and plug in a USB drive with an OTG adapter.",
          "In Files, open the drive (USB-Storage or Storage 1) and copy a small file from it to",
          PHONE_DIR + ".",
          "Do not reboot. Remove the drive, connect the phone to the PC again, and only then",
          "press Enter. The PC loses the phone while the drive is in it, that is normal."],
         [("recovery.log", r"\bcp\b[^\n]*" + OTG + r"/|^" + OTG + r" \| \S+ \| Size: [1-9]",
           "the drive was mounted or a file was copied from it")]),
    Test("otg-backup", "Backup to a USB drive (OTG)", "Backup to external SD card / OTG",
         ["Unplug the phone from the PC and plug in the USB drive.",
          "Choose the drive (USB-Storage or Storage 1) as the storage for the backup and back up",
          "Boot to it.",
          "Do not reboot. Remove the drive, connect the phone to the PC again, and only then",
          "press Enter. The PC loses the phone while the drive is in it, that is normal."],
         [("recovery.log", r"\* Backup Folder: " + OTG + "/", "it went to the USB drive"),
          ("recovery.log", r"\[BACKUP COMPLETED IN", "the backup completed")],
         op="backup"),
    Test("features", "Built-in features", "Built-in features",
         ["Open the terminal and run: id",
          "In Files, make a folder in " + PHONE_DIR + ", rename it and delete it.",
          "Open Mount, the module manager and the Reboot page, without rebooting."],
         [("recovery.log", r"Set page: 'terminal'", "the terminal was opened"),
          ("recovery.log", r"Set page: 'filemanager", "the file manager was used")]),
    Test("settings", "Settings are kept after a reboot", "Settings work and persist after reboot",
         ["In Settings, open the screen settings and drag the brightness to about a third.",
          "In Settings, change the time zone too, and remember it."],
         [(FIRST, r"Set page: 'ext_time'", "the time settings were opened")],
         after=["Check that the brightness and the time zone are still what you set."],
         extra=same_brightness),
    Test("decrypt", "Decrypt /data without a screen lock",
         "Decrypting data without a password prompt when no lock screen is set",
         ["Android must have no screen lock (None or Swipe) for this one.",
          "Check that OrangeFox did not ask for a password, and that Files shows your real",
          "files in internal storage."],
         [("recovery.log", r"Data successfully decrypted", "/data was decrypted"),
          ("recovery.log", r"\A(?!.*do decrypt page first)", "it did not ask for a password")],
         extra=unreadable_names),
    Test("password", "Recovery password", "Recovery password protection",
         ["In Settings, Security, set a password for the recovery. Use a throwaway one like 1234."],
         [(FIRST, r"Set page: 'pass_check'" + SAVED, "a password was set"),
          (SECOND, r"Set page: 'password_enter", "OrangeFox asked for it after the reboot"),
          (SECOND, r"Set page: 'password_check'", "it was entered")],
         after=["OrangeFox asks for the password now. Enter a wrong one first, then the right one."],
         cleanup="Remove the password again in Settings, Security, or every next test asks for it.",
         locked=True),
    Test("flashlight", "Flashlight", "Flashlight",
         ["Turn the flashlight on in OrangeFox and leave it on."],
         [("flashlight.txt", r"^on: [1-9]", "the torch was on"),
          ("flashlight.txt", r"^off: 0", "the torch was off again")],
         collect="flashlight"),
    Test("theme", "Theme is kept after a reboot", "Themes and splash changes persist after reboot",
         ["In Settings, Customization, change the theme and the accent color, and apply them."],
         [(FIRST, r"Set page: 'ext_custom_theme'.*?Set overlay: 'apply_changes'" + SAVED,
           "the theme was changed and saved"),
          (SECOND, LOADED, "the settings were loaded again after the reboot")],
         after=["Check that OrangeFox still has the theme and the color you picked."]),
    Test("splash", "Splash is kept after a reboot", "Themes and splash changes persist after reboot",
         ["In Settings, Customization, change the splash and apply it. A picture must be a PNG",
          "under 4 MB. OrangeFox rewrites its own recovery image for this, so it is the last test."],
         [(FIRST, r"- Flashing repacked image \.\.\.\s+- Succeeded\.", "the new splash was flashed"),
          (SECOND, r"Welcome to OrangeFox Recovery", "OrangeFox still started afterwards")],
         after=["Check that the new splash showed while OrangeFox was starting."],
         cleanup="To get the original splash back, flash the OrangeFox zip again."),
]
BY_NAME = {t.name: t for t in TESTS}


def folder_name(test):
    return f"{TESTS.index(test) + 1:02d}-{test.name}"


def die(msg):
    sys.exit(f"error: {msg}")


ID_PROP_RE = re.compile(rb"(?:ro\.serialno|ro\.boot\.serialno|ro\.boot\.ap_serial|ro\.boot\.em\.did|"
                        rb"ro\.boot\.kg\.ap)\]?(?:=|: \[)(?:0x)?([^\]\s]+)")
UNIQUENO_RE = re.compile(rb"(uniqueno=)[0-9A-Fa-f]+")
PERSONAL_RE = re.compile(rb"(/(?:Android/(?:data|media|obb)|DCIM|Documents|Movies|Music|Notifications|"
                         rb"Pictures|Podcasts|Recordings|Ringtones|Telegram|WhatsApp)/)[^'\"\r\n]+")
# A Linux desktop opens the phone over MTP by itself, and the recovery then
# logs the name of every file it lists, in dozens of wordings. So this keeps
# the few MTP messages known to hold no name and masks all others.
MTP_RE = re.compile(rb"(\[MTP\] )(?!operation: |got command |sending response |sending data|MTP_RESPONSE|mtppipe )"
                    rb"(?:(?![A-Z]:\[MTP\])[^\r\n])+")


def redact(data, serials=()):
    """Remove what identifies the phone or its owner, and nothing else."""
    ids = {s.encode() for s in serials} | set(ID_PROP_RE.findall(data))
    for value in sorted(ids, key=len, reverse=True):
        if len(value) >= 6 and value != b"unknown":
            data = data.replace(value, b"REDACTED")
    data = UNIQUENO_RE.sub(rb"\1REDACTED", data)
    data = PERSONAL_RE.sub(rb"\1<private>", data)
    return MTP_RE.sub(rb"\1<private>", data)


def facts(folder):
    """What the log says about the build, the phone and the ROM. Read from the
    log and not asked, so it can't disagree with what a reviewer sees there."""
    text = ""
    for name in ("post-install.log", SECOND, "recovery.log", FIRST):
        text = read(os.path.join(folder, name))
        if text:
            break

    def find(pattern):
        m = re.search(pattern, text, re.M)
        return m.group(1).strip() if m else ""

    return {
        "release": find(r"^\[Release\]\s*: (.+)$"),
        "built": find(r"^\[Build date\]\s*: (.+)$"),
        "type": find(r"^\[Build type\]\s*: (.+)$"),
        "codebase": find(r"^\[Codebase\]\s*: (.+)$"),
        "model": find(r"^\[?ro\.boot\.em\.model\]?(?:=|: \[)([\w-]+)"),
        "firmware": find(r"^\* \(([A-Z]\d{3}\w{8,})\)$"),
        "android": find(r"^\* (.*\(SDK.*\))$"),
        "rom": find(r"^I:ROM Status: (.+)$"),
    }


def check(test, folder):
    """[(ok, text)] for each proof the test needs, plus warnings (ok=None)."""
    result = []
    for files, pattern, what in test.proof:
        flags = re.M | re.S
        found = False
        for name in files.split("|"):
            text = read(os.path.join(folder, name))
            found = found or bool(text and re.search(pattern, text, flags))
        result.append((found, what))
    for name in ("recovery.log", FIRST, SECOND):
        text = read(os.path.join(folder, name))
        for op, (label, pattern) in OPERATIONS.items():
            count = len(re.findall(pattern, text))
            if count and op != test.op:
                result.append((None, f"{name} also holds {label}; OrangeFox wants one log per operation"))
            elif count > 1:
                result.append((None, f"{name} holds {label} {count} times; one is enough"))
    return result + (test.extra(folder) if test.extra else [])


def show(checks):
    for ok, text in checks:
        print(f"  {'ok     ' if ok else 'note   ' if ok is None else 'MISSING'} {text}")


class Session:
    def __init__(self, path):
        self.path = path
        self.file = os.path.join(path, "session.json")
        self.data = {"tester": "", "results": {}}
        if os.path.exists(self.file):
            with open(self.file, encoding="utf-8") as f:
                self.data = json.load(f)

    def save(self):
        os.makedirs(self.path, exist_ok=True)
        with open(self.file, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=1, ensure_ascii=False)

    def result(self, test):
        return self.data["results"].get(test.name)


class Phone:
    def __init__(self, serial=None):
        self.adb = shutil.which("adb")
        if not self.adb:
            die("adb not found. Install Android platform-tools and make sure 'adb devices' works")
        self.args = ["-s", serial] if serial else []
        self.boot_id = None

    def run(self, *args, timeout=30):
        try:
            p = subprocess.run([self.adb, *self.args, *args], stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, timeout=timeout)
        except subprocess.TimeoutExpired:
            return 1, ""
        return p.returncode, p.stdout.decode("utf-8", "replace").replace("\r\n", "\n").strip()

    def sh(self, command):
        code, out = self.run("shell", command)
        return out if code == 0 else ""

    def state(self):
        code, out = self.run("get-state", timeout=10)
        if "more than one" in out:
            die("more than one device is connected. Unplug the others, or pass -s SERIAL")
        return out if code == 0 else ""

    def serial(self):
        code, out = self.run("get-serialno", timeout=10)
        return [out] if code == 0 and out and " " not in out else []

    def ready(self):
        """The boot id once OrangeFox is up and, if it asked, unlocked."""
        if self.state() != "recovery":
            return None
        out = self.sh("cat /proc/sys/kernel/random/boot_id; "
                      "grep -c 'Welcome to OrangeFox' /tmp/recovery.log").split()
        return out[0] if len(out) == 2 and out[1] != "0" else None

    def wait(self, old=None):
        start, hint = time.time(), 0
        while True:
            boot_id = self.ready()
            if boot_id and boot_id != old:
                self.boot_id = boot_id
                return
            if time.time() - start > 45 * (hint + 1):
                hint += 1
                print("  Still waiting for OrangeFox over adb. If it asks for a PIN or password, enter it.\n"
                      "  Otherwise check the cable, or boot the phone to recovery by hand.")
            time.sleep(2)

    def boot_recovery(self):
        """Start the recovery fresh, so /tmp/recovery.log holds nothing older."""
        old = self.ready()
        while not self.state():
            input("  No phone over adb. Connect it, in Android with USB debugging or in recovery, "
                  "and press Enter: ")
        self.run("reboot", "recovery")
        self.wait(old)

    def pull(self, remote, local):
        """Pull a file and write only its redacted copy to disk."""
        with tempfile.TemporaryDirectory() as tmp:
            raw = os.path.join(tmp, "file")
            code, _ = self.run("pull", remote, raw, timeout=180)
            if code != 0 or not os.path.exists(raw):
                return False
            with open(raw, "rb") as f:
                data = f.read()
        with open(local, "wb") as f:
            f.write(redact(data, self.serial()))
        return True


def ask(question, choices):
    while True:
        answer = input(question).strip().lower()[:1]
        if answer in choices:
            return answer


def find_release_file(folder, ext):
    found = sorted(glob.glob(os.path.join(folder, f"OrangeFox-*{ext}")))
    if len(found) > 1:
        die(f"more than one OrangeFox-*{ext} in {folder}. Keep only the release you are testing: "
            + ", ".join(os.path.basename(f) for f in found))
    return found[0] if found else None


def steps_with_files(phone, test, files):
    """Put the release's zip or image on the phone if it was found on the PC."""
    names = {"zip": "the OrangeFox zip of this release", "img": "the OrangeFox .img of this release"}
    for kind in names:
        if not any("{" + kind + "}" in s for s in test.steps):
            continue
        path = files[kind]
        if path:
            print(f"  Copying {os.path.basename(path)} to the phone ...")
            phone.sh(f"mkdir -p {PHONE_DIR}")
            code, _ = phone.run("push", path, f"{PHONE_DIR}/{os.path.basename(path)}", timeout=600)
            if code == 0:
                names[kind] = f"{PHONE_DIR}/{os.path.basename(path)}"
                continue
        names[kind] += " (copy it to the phone first)"
    return [s.format(**names) for s in test.steps]


def print_steps(steps):
    print()
    for line in steps:
        print(f"  {line}")
    print()


def attempt(phone, test, folder, files):
    """Run a test once. Returns False if its log was lost and it has to be repeated."""
    print("  Rebooting to recovery for a clean log ...")
    phone.boot_recovery()
    stamps = "stat -c %Y-%s " + " ".join(f"{FOX_LOGS}/{n}" for n in ("install.log", "post-install.log"))
    before = phone.sh(stamps + " 2>/dev/null; true")
    steps = steps_with_files(phone, test, files)
    if test.collect == "sdcard" or "otg" in test.name:
        phone.sh(f"mkdir -p {PHONE_DIR}")
    print_steps(steps)
    input("  Press Enter when that is done: ")

    started = phone.boot_id
    if test.collect == "install":
        phone.wait(started)
        if phone.sh(stamps + " 2>/dev/null; true") == before:
            print(f"  {FOX_LOGS} has no new install.log, so the zip was not installed.")
            return False
        for name in ("install.log", "post-install.log"):
            phone.pull(f"{FOX_LOGS}/{name}", os.path.join(folder, name))
        return True

    phone.wait()
    if phone.boot_id != started:
        print("  The phone rebooted during the test, and the recovery log is lost at every reboot.")
        return False
    if test.collect == "flashlight":
        on = phone.sh(f"cat {TORCH}")
        if on in ("", "0"):
            input("  The phone says the flashlight is off. Turn it on, leave it on, and press Enter: ")
            on = phone.sh(f"cat {TORCH}")
        input("  Now turn it off and press Enter: ")
        off = phone.sh(f"cat {TORCH}")
        with open(os.path.join(folder, "flashlight.txt"), "w", encoding="utf-8") as f:
            f.write(f"{TORCH}\non: {on}\noff: {off}\n\nKernel log:\n"
                    + phone.sh("dmesg | grep sm5714-fled | tail -n 20") + "\n")
    if test.collect == "sdcard":
        with open(os.path.join(folder, "mounts.txt"), "w", encoding="utf-8") as f:
            f.write(phone.sh("grep ' /sdcard1 ' /proc/mounts; df -h /sdcard1") + "\n")
    if not phone.pull("/tmp/recovery.log", os.path.join(folder, FIRST if test.after else "recovery.log")):
        print("  Could not copy /tmp/recovery.log from the phone.")
        return False

    if test.after:
        # Not with adb: OrangeFox saves its settings when it reboots the phone
        # itself, so an adb reboot loses them and the test would fail wrongly
        print("  Now reboot to recovery on the phone, with OrangeFox's own Reboot page.")
        if test.locked:
            print_steps(test.after)
        phone.wait(started)
        if not test.locked:
            print_steps(test.after)
        input("  Press Enter when that is done: ")
        phone.wait()
        if not phone.pull("/tmp/recovery.log", os.path.join(folder, SECOND)):
            print("  Could not copy /tmp/recovery.log from the phone.")
            return False
    return True


def run_test(phone, test, session, files):
    print(f"\n[{TESTS.index(test) + 1}/{len(TESTS)}] {test.title}  ({test.name})")
    answer = ask("  Enter to start, s to skip, q to stop here: ", ("", "s", "q"))
    if answer == "q":
        return False
    if answer == "s":
        reason = input("  Why (no card, reader broken, ...)? ").strip()
        session.data["results"][test.name] = {"status": "skipped", "note": reason}
        session.save()
        return True

    folder = os.path.join(session.path, folder_name(test))
    while True:
        shutil.rmtree(folder, ignore_errors=True)
        os.makedirs(folder)
        if not attempt(phone, test, folder, files):
            if ask("  Repeat the test? [y/n] ", ("y", "n")) == "y":
                continue
            shutil.rmtree(folder)
            return True
        checks = check(test, folder)
        print("  The log shows:")
        show(checks)
        answer = ask("  Did it work on the phone? y = yes, n = no, r = repeat the test: ", ("y", "n", "r"))
        if answer == "y" and any(ok is False for ok, _ in checks):
            print("  OrangeFox only counts what the log shows, and something is MISSING above.")
            answer = ask("  Repeat the test? [y/n] ", ("y", "n"))
            answer = "r" if answer == "y" else "y"
        if answer != "r":
            break
    note = ""
    if answer == "n":
        note = input("  What happened? ").strip()
        debug = os.path.join(folder, "debug")
        os.makedirs(debug)
        phone.sh("dmesg > /tmp/ofox-dmesg.txt; logcat -d > /tmp/ofox-logcat.txt")
        for name in ("dmesg.txt", "logcat.txt"):
            phone.pull(f"/tmp/ofox-{name}", os.path.join(debug, name))
    session.data["results"][test.name] = {"status": "passed" if answer == "y" else "failed", "note": note,
                                          "time": time.strftime("%Y-%m-%d %H:%M"), **facts(folder)}
    session.save()
    if test.cleanup:
        print(f"  {test.cleanup}")
    return True


def zip_folder(folder, target):
    base = os.path.basename(os.path.normpath(folder))
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for root, dirs, names in os.walk(folder):
            dirs.sort()
            for name in sorted(names):
                path = os.path.join(root, name)
                z.write(path, os.path.join(base, os.path.relpath(path, folder)))


def cmd_list(args):
    session = Session(args.out)
    for i, test in enumerate(TESTS, 1):
        result = session.result(test) or {}
        note = f" ({result['note']})" if result.get("note") else ""
        print(f"{i:2}  {test.name:15} {test.title:38} {result.get('status', '-')}{note}")


def drop_old_build(phone, session):
    """Forget results from another build, as all logs have to be of one release."""
    if not any(r.get("built") for r in session.data["results"].values()):
        return
    if not phone.ready():
        print("\nRebooting to recovery to see which build is installed ...")
        phone.boot_recovery()
    build = phone.sh("grep -m1 '^\\[Build date\\]' /tmp/recovery.log").partition(":")[2].strip()
    old = [n for n, r in session.data["results"].items() if r.get("built") and r["built"] != build]
    if build and old:
        print(f"\nThe phone has the build of {build}. These results are from another build:\n"
              f"  {', '.join(old)}")
        if ask("  Run them again? [y/n] ", ("y", "n")) == "y":
            for name in old:
                del session.data["results"][name]
            session.save()


def cmd_run(args):
    unknown = [n for n in args.tests if n not in BY_NAME]
    if unknown:
        die(f"no test named {', '.join(unknown)}. See: test-suite.py list")
    files = {"zip": find_release_file(args.files, ".zip"), "img": find_release_file(args.files, ".img")}
    phone = Phone(args.serial)
    session = Session(args.out)
    print("Before you start:\n"
          "  - Back up what matters on the phone. These tests write to its partitions.\n"
          "  - Install the exact release you are testing.\n"
          "  - Set Android's screen lock to None or Swipe. One test needs it, and the others\n"
          "    then start without a PIN at every reboot. Set it again when you are done.\n"
          f"  - For copied files use {PHONE_DIR} on the phone, not your own folders.")
    for kind, ext in (("zip", ".zip"), ("img", ".img")):
        print(f"  - Release {ext}: {os.path.basename(files[kind]) if files[kind] else 'not found in ' + args.files}")
    if not session.data["tester"]:
        session.data["tester"] = input("\nYour name for the credits (Telegram, XDA or GitHub): ").strip()
        session.save()

    try:
        if not args.tests:
            drop_old_build(phone, session)
        todo = [BY_NAME[n] for n in args.tests] or [t for t in TESTS if not session.result(t)]
        for test in todo:
            if not run_test(phone, test, session, files):
                break
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. The test you were on is not saved, the ones before it are.")

    if not session.data["results"]:
        return
    target = os.path.normpath(args.out) + ".zip"
    zip_folder(args.out, target)
    left = [t.name for t in TESTS if not session.result(t)]
    print()
    if left:
        print(f"Not done yet: {', '.join(left)}\nRun the same command again to continue.")
    print(f"Results so far: {target}. Send this file to the maintainer.")


def unpack(source, tmp, index):
    """A tester's results as a folder, from a folder or a zip."""
    if os.path.isdir(source):
        return source
    target = os.path.join(tmp, str(index))
    try:
        with zipfile.ZipFile(source) as z:
            z.extractall(target)   # extractall drops absolute paths and ".."
    except (OSError, zipfile.BadZipFile) as e:
        die(f"{source}: {e}")
    for root, _, names in os.walk(target):
        if "session.json" in names:
            return root
    die(f"{source} is not a result of 'test-suite.py run'")


def build_time(built):
    try:
        return time.mktime(time.strptime(built, "%a %b %d %H:%M:%S %Y"))
    except ValueError:
        return 0


def cell(text):
    return (text or "").replace("|", "/")


def cmd_pack(args):
    with tempfile.TemporaryDirectory() as tmp:
        found = []   # (test, tester, folder, result, facts, checks)
        skipped = {}
        for i, source in enumerate(args.results):
            session = Session(unpack(source, tmp, i))
            tester = session.data["tester"] or os.path.basename(source)
            for test in TESTS:
                result = session.result(test)
                folder = os.path.join(session.path, folder_name(test))
                if result and result["status"] == "skipped":
                    skipped.setdefault(test.name, []).append(f"{tester}: {result['note'] or 'skipped'}")
                elif result and os.path.isdir(folder):
                    # Checked again here, so a hand-edited session can't pass a test
                    found.append((test, tester, folder, result, facts(folder), check(test, folder)))
        builds = {f[4]["built"] for f in found if f[4]["built"]}
        if not builds:
            die("no test logs in these results")
        build = max(builds, key=build_time)
        old = {}
        for test, tester, _, _, fact, _ in found:
            if fact["built"] != build:
                old.setdefault((tester, fact["built"] or "unknown"), []).append(test.name)
        for (tester, built), names in old.items():
            print(f"left out, from another build ({built}): {len(names)} tests by {tester}")

        def rank(entry):
            checks = entry[5]
            return (entry[3]["status"] == "passed", all(ok is not False for ok, _ in checks),
                    all(ok for ok, _ in checks))

        best = {}
        for entry in found:
            if entry[4]["built"] == build and (entry[0].name not in best or rank(entry) > rank(best[entry[0].name])):
                best[entry[0].name] = entry

        info = next(e[4] for e in best.values())
        out = args.out or f"ofox-a15-{info['release']}-logs"
        if os.path.exists(out):
            die(f"{out} exists. Remove it or pass -o")
        rows, problems, notes = [], [], []
        for test in TESTS:
            entry = best.get(test.name)
            if not entry:
                why = "; ".join(skipped.get(test.name, []))
                problems.append(f"{test.name}: no log from this build" + (f" ({why})" if why else ""))
                rows.append(f"| {test.wiki} | {test.title} | Not tested | | |")
                continue
            _, tester, folder, result, fact, checks = entry
            target = os.path.join(out, folder_name(test))
            os.makedirs(target)
            for name in sorted(os.listdir(folder)):
                path = os.path.join(folder, name)
                if os.path.isfile(path):   # debug/ stays out, it is for the maintainer
                    with open(path, "rb") as src, open(os.path.join(target, name), "wb") as dst:
                        dst.write(redact(src.read()))
            passed = result["status"] == "passed"
            if not passed:
                # OrangeFox accepts bugs as long as they are documented
                notes.append(f"{test.name}: failed ({result['note'] or 'no note'}). "
                             "Fix it or list it as a known issue")
            else:
                problems += [f"{test.name}: the log does not show that {text}"
                             for ok, text in checks if ok is False]
            notes += [f"{test.name}: {text}" for ok, text in checks if ok is None]
            phone = " ".join(filter(None, [fact["model"], fact["firmware"]]))
            rows.append(f"| {test.wiki} | [{test.title}]({folder_name(test)}/) | "
                        f"{'Works' if passed else 'Fails: ' + cell(result['note'])} | {cell(tester)} | "
                        f"{cell(phone)}, {cell(fact['android'] or fact['rom'])} |")

    tree = args.tree or "TODO: GitLab link to the device tree"
    thread = args.thread or "TODO: link to the XDA thread"
    if not args.tree or "gitlab.com/" not in args.tree:
        problems.append("--tree: OrangeFox asks for the device tree on GitLab, not on GitHub")
    if not args.thread:
        problems.append("--thread: the XDA thread is missing")
    header = (f"- Device: Samsung Galaxy A15 4G (SM-A155F, SM-A155M), codename a15\n"
              f"- Device tree: {tree}\n- XDA thread: {thread}\n"
              f"- Build: OrangeFox {info['release']} {info['type']}, built {build}, "
              f"codebase {info['codebase']}\n")
    with open(os.path.join(out, "README.md"), "w", encoding="utf-8") as f:
        f.write(f"# OrangeFox for the Galaxy A15 (a15): test logs\n\n{header}\n"
                "Each folder holds the log of one operation, from a fresh start of the recovery.\n"
                "`install.log` and `post-install.log` are in "
                f"[{folder_name(TESTS[0])}]({folder_name(TESTS[0])}/).\n\n"
                "Serial numbers were replaced with `REDACTED`. Personal file names, and the MTP debug lines\n"
                "that list them, were replaced with `<private>`. Nothing else was changed.\n\n"
                "| OrangeFox test suite | Test | Result | Tester | Phone and ROM |\n|---|---|---|---|---|\n"
                + "\n".join(rows) + "\n| MIUI OTA | Not a Xiaomi device | Not applicable | | |\n")
    zip_folder(out, out + ".zip")
    message = out + "-message.txt"
    with open(message, "w", encoding="utf-8") as f:
        f.write("Hi, I would like to maintain OrangeFox for the Samsung Galaxy A15 4G.\n\n" + header +
                f"- Logs: {os.path.basename(out)}.zip (attached), one folder per test. install.log and "
                f"post-install.log are in {folder_name(TESTS[0])}\n"
                "- Known issues: TODO, the same list as in the XDA thread\n")

    print(f"\nBuild: {info['release']} {info['type']}, built {build}")
    print(f"Tests with a log: {len(best)} of {len(TESTS)}")
    print(f"Package: {out}.zip\nMessage for #apply-for-maintainer: {message}")
    if notes:
        print("\nWorth a look:")
        for n in notes:
            print(f"  - {n}")
    if problems:
        print("\nNot ready to send yet:")
        for p in problems:
            print(f"  - {p}")
        sys.exit(1)
    print("\nComplete. Read through the logs once before you post them.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name, func, text in (("list", cmd_list, "show the tests and what is done"),
                             ("run", cmd_run, "run the tests that are not done yet, or the ones named")):
        p = sub.add_parser(name, help=text)
        p.set_defaults(func=func)
        p.add_argument("-o", "--out", default="ofox-a15-tests", help="folder for the results (default: %(default)s)")
        if name == "run":
            p.add_argument("tests", nargs="*", metavar="TEST")
            p.add_argument("--files", default=".", help="folder with the release's OrangeFox-*.zip and .img "
                                                        "(default: the current folder)")
            p.add_argument("-s", "--serial", help="adb serial, if more than one device is connected")
    p = sub.add_parser("pack", help="merge testers' results into one application package")
    p.set_defaults(func=cmd_pack)
    p.add_argument("results", nargs="+", metavar="RESULT", help="a tester's results, folder or zip")
    p.add_argument("-o", "--out", help="folder to create (default: ofox-a15-<release>-logs)")
    p.add_argument("--tree", help="GitLab link to the device tree")
    p.add_argument("--thread", help="link to the XDA thread")
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
