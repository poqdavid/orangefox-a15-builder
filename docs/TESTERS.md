# Testing OrangeFox on the Galaxy A15

OrangeFox only accepts a new device with a log that proves every feature, one
log per feature. `test-suite.py` walks you through the tests one by one,
collects each log, checks it and packs everything into one zip to send back.

You don't have to do all of them. No MicroSD card or a broken port? Skip that
test and say why, and another tester can cover it.

## What you need

- A Galaxy A15 4G (SM-A155F or SM-A155M) with an unlocked bootloader
- **A backup of everything you care about, off the phone.** The tests write to
  the phone's partitions
- A PC with [adb](https://developer.android.com/tools/releases/platform-tools)
  and Python 3.8 or newer. Check with `adb devices` and `python3 --version`
  (on Windows: `python --version`)
- If you have them: a MicroSD card, a USB drive and an OTG adapter
- A zip you would flash anyway: a ROM is best, otherwise a kernel, Magisk or a
  module

## Before you start

1. Put these in one folder on the PC:
   - the `.zip` and the `.img` of the release you are testing
   - [test-suite.py](https://raw.githubusercontent.com/poqdavid/orangefox-a15-builder/main/tools/test-suite.py)
     (right click, Save as)
2. Install that release on the phone if you haven't yet.
3. In Android, set the screen lock to **None** or **Swipe**. One test needs it,
   and without it you would enter your PIN at every one of the many reboots.
   Android removes your fingerprints with it, so you add those again later.
4. Close file managers on the PC that open the phone by themselves.

## Run it

Connect the phone, open a terminal in that folder and run:

    python3 test-suite.py run

On Windows, write `python` instead of `python3` in all of these commands.

For every test the script reboots the phone to OrangeFox, tells you what to do,
and waits for Enter. Then it shows what the log proves:

    [4/16] Backup to internal storage  (backup)
      ...
      The log shows:
      ok      it went to internal storage
      ok      the backup completed
      Did it work on the phone? y = yes, n = no, r = repeat the test:

- `MISSING` means the log doesn't prove the test. Repeat it with `r`.
- `note` is a hint, for example that you did two things in one test.
- If something really doesn't work, answer `n` and describe it. That is just as
  useful, and the script adds the logs needed to fix it.
- **Do only what the test asks, and don't reboot by hand**, unless it tells you
  to. The recovery's log is lost at every reboot. When it does ask for a reboot,
  use OrangeFox's own Reboot page.

You can stop with `q` and run the same command later to continue. To repeat one
test, name it:

    python3 test-suite.py list
    python3 test-suite.py run backup restore

All logs have to be from the same release. After installing a newer one, start
`run` again and it offers to repeat the tests from the old build.

## Send it

Send `ofox-a15-tests.zip` to the maintainer. Afterwards, set your screen lock
again, remove the recovery password if you left one, and delete the `OFoxTest`
folder and the test backup from the phone.

The logs may end up on OrangeFox's Discord. The script removes serial numbers
and the names of personal files. It can't know every private detail, so use the
`OFoxTest` folder for test files instead of your own pictures.

## If something goes wrong

- **"Still waiting for OrangeFox"**: enter the PIN or recovery password if it
  asks for one, otherwise check the cable. In an OTG test the PC loses the phone
  while the drive is in it. That is normal: unplug the drive and connect the PC
  again before you press Enter.
- **"adb not found"**: install platform-tools, or run the script from the folder
  that has `adb` in it on Windows.
- **The phone doesn't start OrangeFox any more**: hold Volume Up and Power with
  a USB cable connected. If that doesn't help, flash the release's `-odin.tar`
  in Odin's AP slot again.
