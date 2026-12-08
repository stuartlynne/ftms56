# Experimental btusb packet-ordering workaround

This is a diagnostic kernel-module patch, separate from the ftms56 application.
It is not an upstream-approved fix or a requirement for ordinary installations.
The patch modifies Linux's GPL-licensed `drivers/bluetooth/btusb.c` and remains
under that source's licence.

## Motivation and scope

The Windows client trace on zbook5 showed an ATT MTU request arriving over USB
bulk before the interrupt endpoint delivered its LE connection-complete event.
The Bluetooth core discarded the early packet as an unknown connection handle.
See [validation.md](validation.md) for the timestamps and control experiments.

Ubuntu 6.14.0-37-generic has `CONFIG_BT=m`, `CONFIG_BT_HCIBTUSB=m`,
`CONFIG_BT_HCIBTUSB_POLL_SYNC=y`, and `CONFIG_HZ=1000`. Its existing btusb queue
waits for one USB interrupt polling interval, which can be insufficient.

[The patch](../patches/btusb-poll-sync-floor.patch) leaves the Bluetooth core
and its ABI unchanged. It adds a read-only `poll_sync_min_ms` parameter, capped
at 20 ms, to floor the existing queue delay. The experiment uses 4 ms. It also
enqueues incoming HCI events before scheduling queued ACL data for delivery.
A value of zero retains the stock delay, but still includes the event-ordering
change. The delay applies to btusb controllers with poll synchronization enabled,
not just Play traffic; the experiment can add a few milliseconds to BLE data.
This is a bounded timing workaround, not a guarantee for arbitrarily late events.

References:

- [Upstream report describing HZ=1000 and endpoint lag](https://lkml.iu.edu/2607.2/06216.html)
- [Larger Bluetooth-core patch proposal and review](https://patchew.org/linux/3ebd064b6e7a9d3d8d72f1da618765affbd30cd7.1785459643.git.amirabudubai%40gmail.com/)

## Reproducing the build

The test uses Ubuntu source package `linux-source-6.14.0` version
`6.14.0-37.37`, matching the installed headers and kernel. Package SHA-256:
`74992f990b2b0c87be40a44669fc2291be69a9bb655bff9c229c84aa2bf9a793`.
Apply the patch to that source tree, copy `drivers/bluetooth/btusb.c` and its
local headers into a separate build directory, and create a Makefile containing
`obj-m += btusb.o`. Build with the matching installed headers:

```sh
make -C /lib/modules/6.14.0-37-generic/build \
  M=/home/sl/ftms56-kernel/module CC=x86_64-linux-gnu-gcc-14 modules
```

The resulting module's version magic matches the running kernel. All 133 imported
symbols shared with stock have matching version CRCs; the additional import is
`param_ops_uint`. BTF generation was skipped because the matching `vmlinux` was
not available. Secure Boot is disabled on this test host.

Candidate SHA-256:
`47ae4d27b9aa7d1994c9b6a707e4b64412d225a282f94e6c739292b22f8cd6fb`.
Original compressed stock-module SHA-256:
`9ffa98c73aa0ea0b587d6f520ca9ce75fd890db52187526af0c0475e1f3d19fb`.

## Deployment and rollback

Do not hot-reload btusb on this host in its current kernel. The initial test
removed helper modules along with btusb, so `insmod` failed on missing symbols.
The cleanup restored the stock module. During that reload, stock hit duplicate
`isoc_alt` sysfs entries, followed by a USB suspend refcount warning and kernel
page fault. A subsequent unload stuck in uninterruptible sleep. The candidate
had not initialized. The user authorized a recovery reboot.

The boot experiment keeps the original module intact and places the candidate at
`/lib/modules/6.14.0-37-generic/updates/ftms56/btusb.ko`, with
`/etc/modprobe.d/90-ftms56-btusb-test.conf` containing:

```conf
options btusb poll_sync_min_ms=4
```

Run `depmod` for this exact kernel. If btusb is in the initramfs, retain an image
backup and rebuild the initramfs before rebooting. Confirm the running candidate
using `/sys/module/btusb/parameters/poll_sync_min_ms`; `modinfo` alone only reports
the module selected on disk. Resolve adapters by Bluetooth address after reboot.

To roll back, remove only those two newly created files, run
`sudo depmod -a 6.14.0-37-generic`, rebuild the initramfs if it was changed, and
reboot. Do not attempt another live unload. A kernel upgrade needs a separately
built and validated module; this file is specific to 6.14.0-37-generic.

Build artifacts and crash evidence are retained under ignored
`.local/kernel-patch/` locally and `/home/sl/ftms56-kernel/` on zbook5.

## Initial post-reboot result

On 2026-11-03 the user reported the machine had been stuck mid-boot and completed
the restart locally. The running module exposes `poll_sync_min_ms=4`. All three
radios initialized, with no recurrence of the refcount warning or page fault.
The older `Unexpected advertising set terminated event` messages still occur
during disconnects; this patch has not eliminated them. The unsigned-module
notice is expected for this locally built candidate with Secure Boot disabled.

The first three Windows reconnect tests against `0C:EF:15:47:87:15` all completed
the Play encryption handshake and received three authenticated notifications.
The HCI capture shows the connection-complete event before Windows' initial MTU
request, followed by a successful MTU response. There were no unknown-handle
messages. This is encouraging but does not establish long-ride reliability.
The fuller two-controller results are recorded in [validation.md](validation.md).

Adapter enumeration changed after reboot: Intel `04:EA:56:18:36:E7` became hci1,
left `0C:EF:15:47:87:15` became hci2, and right `3C:78:95:84:CC:B7` became hci0.
The trainer/power-meter configuration was backed up and changed to use hci1.
The Play configuration already resolves adapter addresses and needed no change.
Recheck enumeration after future reboots before using configurations with hci
indices. The missing `avahi-utils` package was installed to enable trainer mDNS
publication on this host.

## zbook2 deployment — 2026-11-04

Installed the same verified candidate on `zbook2` (hostname `zbookg2`), Ubuntu
25.04, kernel `6.14.0-37-generic`. Its stock module and kernel configuration hashes
match zbook5 exactly, Secure Boot is disabled, and all 133 shared symbol CRCs
match; the only extra import is `param_ops_uint`. Reused candidate SHA-256
`47ae4d27b9aa7d1994c9b6a707e4b64412d225a282f94e6c739292b22f8cd6fb`.
The source, local headers, patch, stock source, candidate and preflight report are
in `/home/sl/ftms56-kernel/` on zbook2. The original installed stock module is
untouched and an additional backup is `btusb.stock.ko.zst` in that directory.

Installed to the same kernel-specific `updates/ftms56/btusb.ko` path with the
same `90-ftms56-btusb-test.conf` setting. btusb was absent from the initramfs, so
no boot-image modification was needed. Rebooted without a live module unload.
After reboot, the running source version is `E901AA8119E292731B4D4EB` and sysfs
reports `poll_sync_min_ms=4`. The built-in Intel adapter is hci0,
`A4:C4:94:C6:64:79`. The boot log shows normal Bluetooth initialization, with only
the expected unsigned/out-of-tree module notices and no matching page-fault,
refcount, Oops or unknown-handle errors.

The previously stopped, boot-enabled ftms56 user service was temporarily disabled
for reboot to avoid competing with zbook5. Its enabled setting was restored after
boot, without starting the service. Only the built-in radio is currently present;
external dongles and virtual Play connection testing on this host remain pending.
Rollback uses the same two-file removal and depmod/reboot procedure above; no
initramfs restoration is needed for this installation.

## i3nuc deployment — 2026-11-19

The NUC's stock `6.17.0-5-generic` reproduced the initial ATT packet ordering
failure. In `reconnect.btsnoop`, left Windows MTU request at 4.866212 s preceded
LE Enhanced Connection Complete at 4.867952 s (1.740 ms). Linux logged an ACL
packet for unknown connection handle 24; Windows service discovery stalled.

Adapted the same bounded workaround to Ubuntu source `6.17.0-5.5`: see
[6.17 patch](../patches/btusb-poll-sync-floor-6.17.patch). Unlike the earlier
source, this version does not have the auto-isoc-alt code in `btusb_recv_event`.
Applied with zero fuzz and built against installed matching headers using GCC
15.2.0 (Ubuntu package revision 4ubuntu4; kernel compiler revision 4ubuntu2).
The compiler reported that revision difference; module version magic matches
stock and all 134 shared imported symbol CRCs match, with only `param_ops_uint`
added. BTF generation was skipped because the matching vmlinux is unavailable.

- Source deb SHA-256: `6a05b2f9f75b3afe1cf76a6952504102778f44981d37dba816ab32c2c555715c`
- Candidate SHA-256: `3b7bf815bfece513ea33c2f7d7bf6e5c999670df5a5586e9a0e7d3fdaca12ac8`
- Stock compressed module SHA-256: `ca5f90c2cc622ce8609089294338954d225972c0e9d61940e28cfe4409860236`

Secure Boot disabled. Candidate installed under
`/lib/modules/6.17.0-5-generic/updates/ftms56/btusb.ko`, with
`/etc/modprobe.d/90-ftms56-btusb-test.conf` setting `poll_sync_min_ms=4`. Stock
module retained and verified unchanged. Build, verification JSON, source and
installation/rollback scripts: `/home/sl/ftms56-kernel/6.17.0-5/`.

Rollback: `sudo bash /home/sl/ftms56-kernel/6.17.0-5/rollback.sh`, then reboot.
Do not hot-unload btusb. This module is specific to this kernel; a future kernel
upgrade needs a new build or validation that upstream fixes cover the issue.

Post-reboot verification: boot ID changed to
`f87741f0-47d2-4148-bb89-2800037eea63` and the running module exposes
`/sys/module/btusb/parameters/poll_sync_min_ms = 4`. All three adapters were
recognized. The bridge recovered automatically after one early network-not-ready
startup, then reported trainer DIRCON 10 Hz and BLE standby about 1 Hz.

Initial HCI capture shows connection-complete before the MTU request on both
virtual radios, with MTU responses returned. On left hci2, completion at
23.267899 s precedes MTU request at 23.270019 s; response sent at 23.350643 s.
No unknown-handle errors found in the new kernel boot at this checkpoint.
Right encrypted Play handshake succeeded; the interrupted Zwift session did
not yet initialize left. Requested a fresh Zwift restart and waking physical
Plays before claiming complete pairing or ride validation.
