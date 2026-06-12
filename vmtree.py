#!/usr/bin/env python
"""
vmtree.py — View running VMs and their RAM usage as a tree.

Supports: KVM/QEMU (via virsh), VirtualBox (via VBoxManage),
          VMware (via vmrun), and process-based heuristic fallback.

Usage:
    python vmtree.py [--all] [--sort {name,ram}] [--unit {mb,gb}] [--no-color]

Requirements: Python 3.6+, psutil  (pip install psutil)
"""

from __future__ import print_function

import argparse
import json
import os
import subprocess
import sys

try:
    import psutil
except ImportError:
    print("Error: psutil is required.  Run: pip install psutil", file=sys.stderr)
    sys.exit(1)

# ── ANSI colours ─────────────────────────────────────────────────────────────

RESET  = "\033[0m"
BOLD   = "\033[1m"
CYAN   = "\033[96m"
GREEN  = "\033[92m"
YELLOW = "\033[93m"
RED    = "\033[91m"
DIM    = "\033[2m"
BLUE   = "\033[94m"

USE_COLOR = sys.stdout.isatty()


def colorize(text, *codes):
    if not USE_COLOR:
        return text
    return "".join(codes) + text + RESET


# ── Helpers ───────────────────────────────────────────────────────────────────

def run(cmd, timeout=8):
    """Run a shell command and return (stdout, returncode)."""
    try:
        p = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=isinstance(cmd, str),
        )
        out, _ = p.communicate(timeout=timeout)
        return out.decode("utf-8", errors="replace"), p.returncode
    except (OSError, subprocess.TimeoutExpired):
        return "", 1


def mb_to_display(mb, unit="mb"):
    if unit == "gb":
        return "{:.2f} GB".format(mb / 1024.0)
    return "{:.0f} MB".format(mb)


def ram_bar(used_mb, total_mb, width=20):
    """Return a small ASCII bar representing RAM fill."""
    if total_mb <= 0:
        return ""
    ratio = min(used_mb / float(total_mb), 1.0)
    filled = int(ratio * width)
    bar = "█" * filled + "░" * (width - filled)
    pct = ratio * 100
    color = GREEN if pct < 60 else (YELLOW if pct < 85 else RED)
    return "[" + colorize(bar, color) + "] {:.0f}%".format(pct)


# ── Hypervisor backends ───────────────────────────────────────────────────────

class VM(object):
    """Represents a single virtual machine."""
    __slots__ = ("name", "hypervisor", "state", "ram_total_mb", "ram_used_mb", "pid")

    def __init__(self, name, hypervisor, state="running",
                 ram_total_mb=0, ram_used_mb=0, pid=None):
        self.name = name
        self.hypervisor = hypervisor
        self.state = state
        self.ram_total_mb = ram_total_mb
        self.ram_used_mb = ram_used_mb
        self.pid = pid


def _virsh_vms(show_all=False):
    """Collect VMs from KVM/QEMU via virsh."""
    vms = []
    cmd = "virsh list --all" if show_all else "virsh list"
    out, rc = run(cmd)
    if rc != 0:
        return vms

    for line in out.splitlines()[2:]:          # skip header rows
        parts = line.split()
        if len(parts) < 3:
            continue
        dom_id, name, state = parts[0], parts[1], " ".join(parts[2:])
        if not show_all and state != "running":
            continue

        ram_total_mb = 0
        ram_used_mb = 0

        # --- total RAM from domain XML ---
        info_out, info_rc = run("virsh dominfo {}".format(name))
        if info_rc == 0:
            for iline in info_out.splitlines():
                if iline.startswith("Max memory"):
                    try:
                        ram_total_mb = int(iline.split(":")[1].strip().split()[0]) // 1024
                    except (ValueError, IndexError):
                        pass
                if iline.startswith("Used memory"):
                    try:
                        ram_used_mb = int(iline.split(":")[1].strip().split()[0]) // 1024
                    except (ValueError, IndexError):
                        pass

        # --- live balloon stats (more accurate) ---
        stats_out, stats_rc = run(
            "virsh dommemstat {} --period 0".format(name)
        )
        if stats_rc == 0:
            stat_map = {}
            for sline in stats_out.splitlines():
                parts2 = sline.split()
                if len(parts2) == 2:
                    stat_map[parts2[0]] = parts2[1]
            if "rss" in stat_map:
                try:
                    ram_used_mb = int(stat_map["rss"]) // 1024
                except ValueError:
                    pass
            if "actual" in stat_map:
                try:
                    ram_total_mb = int(stat_map["actual"]) // 1024
                except ValueError:
                    pass

        vms.append(VM(
            name=name,
            hypervisor="KVM/QEMU",
            state=state,
            ram_total_mb=ram_total_mb,
            ram_used_mb=ram_used_mb,
        ))
    return vms


def _vbox_vms(show_all=False):
    """Collect VMs from VirtualBox via VBoxManage."""
    vms = []
    cmd = "VBoxManage list {}".format("vms" if show_all else "runningvms")
    out, rc = run(cmd)
    if rc != 0:
        return vms

    for line in out.splitlines():
        # Format: "My VM" {uuid}
        if '"' not in line:
            continue
        name = line.split('"')[1]

        ram_total_mb = 0
        ram_used_mb = 0
        state = "running"

        info_out, info_rc = run('VBoxManage showvminfo "{}" --machinereadable'.format(name))
        if info_rc == 0:
            for iline in info_out.splitlines():
                if iline.startswith("memory="):
                    try:
                        ram_total_mb = int(iline.split("=")[1].strip())
                    except ValueError:
                        pass
                if iline.startswith("VMState="):
                    state = iline.split("=")[1].strip().strip('"')

        # Approximate used RAM from the VMMR3 process
        for proc in psutil.process_iter(["name", "cmdline", "memory_info"]):
            try:
                cmdline = " ".join(proc.info["cmdline"] or [])
                if name in cmdline and "VBoxHeadless" in cmdline or "VirtualBoxVM" in cmdline:
                    ram_used_mb = proc.info["memory_info"].rss // (1024 * 1024)
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        vms.append(VM(
            name=name,
            hypervisor="VirtualBox",
            state=state,
            ram_total_mb=ram_total_mb,
            ram_used_mb=ram_used_mb,
        ))
    return vms


def _vmware_vms():
    """Collect VMs from VMware Workstation/Fusion via vmrun."""
    vms = []
    out, rc = run("vmrun list")
    if rc != 0 or "Total running VMs" not in out:
        return vms

    for line in out.splitlines():
        if line.startswith("Total") or not line.strip():
            continue
        vmx_path = line.strip()
        name = os.path.splitext(os.path.basename(vmx_path))[0]

        ram_total_mb = 0
        if os.path.isfile(vmx_path):
            try:
                with open(vmx_path) as f:
                    for vline in f:
                        if vline.strip().startswith("memsize"):
                            ram_total_mb = int(vline.split("=")[1].strip().strip('"'))
                            break
            except (OSError, ValueError):
                pass

        ram_used_mb = 0
        for proc in psutil.process_iter(["name", "cmdline", "memory_info"]):
            try:
                cmdline = " ".join(proc.info["cmdline"] or [])
                if vmx_path in cmdline:
                    ram_used_mb = proc.info["memory_info"].rss // (1024 * 1024)
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass

        vms.append(VM(
            name=name,
            hypervisor="VMware",
            state="running",
            ram_total_mb=ram_total_mb,
            ram_used_mb=ram_used_mb,
        ))
    return vms


# Processes whose presence strongly implies a guest VM
_VM_PROCESS_SIGNATURES = {
    "qemu-system":   "KVM/QEMU",
    "qemu-kvm":      "KVM/QEMU",
    "VBoxHeadless":  "VirtualBox",
    "VirtualBoxVM":  "VirtualBox",
    "vmware-vmx":    "VMware",
    "vmx":           "VMware",
    "hvix64":        "Hyper-V",
    "vmwp.exe":      "Hyper-V",
    "UTMQemuSystem": "UTM/QEMU",
}


def _process_fallback_vms():
    """
    Heuristic: scan processes for known hypervisor executables.
    Used when no hypervisor CLI tool is detected.
    """
    vms = []
    seen_pids = set()
    for proc in psutil.process_iter(["pid", "name", "cmdline", "memory_info"]):
        try:
            pname = proc.info["name"] or ""
            cmdline = proc.info["cmdline"] or []
            mem = proc.info["memory_info"]
            if mem is None:
                continue

            hypervisor = None
            for sig, hv in _VM_PROCESS_SIGNATURES.items():
                if sig.lower() in pname.lower():
                    hypervisor = hv
                    break

            if hypervisor is None:
                continue
            if proc.pid in seen_pids:
                continue
            seen_pids.add(proc.pid)

            # Try to extract a meaningful name from the command line
            name = pname
            for i, arg in enumerate(cmdline):
                if arg.endswith(".xml") or arg.endswith(".vmx") or arg.endswith(".vmdk"):
                    name = os.path.splitext(os.path.basename(arg))[0]
                    break
                if arg == "-name" and i + 1 < len(cmdline):
                    name = cmdline[i + 1].split(",")[0]
                    break

            ram_used_mb = mem.rss // (1024 * 1024)
            # Try to read configured RAM from QEMU -m flag
            ram_total_mb = 0
            for i, arg in enumerate(cmdline):
                if arg == "-m" and i + 1 < len(cmdline):
                    try:
                        val = cmdline[i + 1]
                        if val.endswith("G"):
                            ram_total_mb = int(val[:-1]) * 1024
                        elif val.endswith("M") or val.isdigit():
                            ram_total_mb = int(val.rstrip("M"))
                    except ValueError:
                        pass
                    break

            vms.append(VM(
                name=name,
                hypervisor=hypervisor,
                state="running",
                ram_total_mb=ram_total_mb,
                ram_used_mb=ram_used_mb,
                pid=proc.pid,
            ))
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass
    return vms


# ── Tree renderer ─────────────────────────────────────────────────────────────

def _tree_branch(last):
    return "└── " if last else "├── "


def _tree_indent(last):
    return "    " if last else "│   "


def render_tree(vm_groups, unit="mb", show_pid=False):
    """
    vm_groups: dict  hypervisor -> list of VM
    Returns a list of strings (lines).
    """
    lines = []
    hv_names = sorted(vm_groups.keys())

    # ── header ──
    title = colorize(" VM RAM Tree ", BOLD, CYAN)
    lines.append("")
    lines.append(colorize("┌─", BOLD) + title + colorize("─" * 30, BOLD))
    lines.append("")

    for hv_idx, hv_name in enumerate(hv_names):
        vms = vm_groups[hv_name]
        last_hv = hv_idx == len(hv_names) - 1

        total_hv_ram = sum(v.ram_used_mb for v in vms)
        hv_label = colorize(hv_name, BOLD, BLUE)
        hv_count = colorize("({} VM{})".format(
            len(vms), "s" if len(vms) != 1 else ""), DIM)
        hv_total = colorize(mb_to_display(total_hv_ram, unit), YELLOW)

        branch = _tree_branch(last_hv)
        lines.append(
            colorize(branch, BOLD) +
            hv_label + "  " + hv_count +
            colorize("  total used: ", DIM) + hv_total
        )

        indent = _tree_indent(last_hv)

        for vm_idx, vm in enumerate(sorted(vms, key=lambda v: v.name)):
            last_vm = vm_idx == len(vms) - 1
            vm_branch = indent + _tree_branch(last_vm)
            vm_indent = indent + _tree_indent(last_vm)

            state_color = GREEN if vm.state == "running" else DIM
            state_icon  = "●" if vm.state == "running" else "○"

            name_str  = colorize(vm.name, BOLD)
            state_str = colorize(state_icon + " " + vm.state, state_color)
            used_str  = colorize(mb_to_display(vm.ram_used_mb, unit), GREEN)

            lines.append(
                colorize(vm_branch, BOLD) +
                name_str + "  " + state_str
            )

            # Detail rows
            detail_prefix = colorize(vm_indent, BOLD)

            if vm.ram_total_mb > 0:
                total_str = colorize(mb_to_display(vm.ram_total_mb, unit), CYAN)
                bar = ram_bar(vm.ram_used_mb, vm.ram_total_mb)
                lines.append(
                    detail_prefix +
                    colorize("RAM used:  ", DIM) + used_str +
                    colorize(" / ", DIM) + total_str +
                    "  " + bar
                )
            else:
                lines.append(
                    detail_prefix +
                    colorize("RAM used:  ", DIM) + used_str +
                    colorize("  (total unknown)", DIM)
                )

            if show_pid and vm.pid:
                lines.append(
                    detail_prefix +
                    colorize("PID:       ", DIM) +
                    colorize(str(vm.pid), CYAN)
                )

    lines.append("")

    # ── summary footer ──
    all_vms  = [v for vlist in vm_groups.values() for v in vlist]
    total_mb = sum(v.ram_used_mb for v in all_vms)
    host_mem = psutil.virtual_memory()
    host_total_mb = host_mem.total // (1024 * 1024)
    host_used_mb  = host_mem.used  // (1024 * 1024)

    lines.append(colorize("─" * 50, DIM))
    lines.append(
        colorize("  VMs found:   ", DIM) + colorize(str(len(all_vms)), BOLD)
    )
    lines.append(
        colorize("  VM RAM used: ", DIM) + colorize(mb_to_display(total_mb, unit), BOLD, YELLOW)
    )
    lines.append(
        colorize("  Host RAM:    ", DIM) +
        colorize(mb_to_display(host_used_mb, unit), BOLD) +
        colorize(" / ", DIM) +
        colorize(mb_to_display(host_total_mb, unit), CYAN) +
        "  " + ram_bar(host_used_mb, host_total_mb)
    )
    lines.append(colorize("─" * 50, DIM))
    lines.append("")
    return lines


# ── Main ──────────────────────────────────────────────────────────────────────

def collect_vms(show_all=False):
    vms = []
    found_backend = False

    # Try hypervisor-native CLIs first
    for collector, needs_all in [
        (_virsh_vms,   True),
        (_vbox_vms,    True),
        (_vmware_vms,  False),
    ]:
        try:
            kwargs = {"show_all": show_all} if needs_all else {}
            result = collector(**kwargs)
            if result:
                found_backend = True
                vms.extend(result)
        except Exception:
            pass

    # Fall back to process scanning when no CLI tool responded
    if not found_backend:
        vms.extend(_process_fallback_vms())

    return vms


def main():
    parser = argparse.ArgumentParser(
        description="Display running VMs and their RAM as a tree.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python vmtree.py
  python vmtree.py --all              # include stopped VMs
  python vmtree.py --unit gb          # display RAM in gigabytes
  python vmtree.py --sort ram         # sort VMs by RAM usage
  python vmtree.py --no-color         # plain output (for piping)
  python vmtree.py --pid              # show process IDs
        """,
    )
    parser.add_argument(
        "--all", action="store_true",
        help="Include stopped/paused VMs (where supported)"
    )
    parser.add_argument(
        "--sort", choices=["name", "ram"], default="name",
        help="Sort VMs by name or RAM usage (default: name)"
    )
    parser.add_argument(
        "--unit", choices=["mb", "gb"], default="mb",
        help="RAM display unit (default: mb)"
    )
    parser.add_argument(
        "--no-color", action="store_true",
        help="Disable ANSI colour output"
    )
    parser.add_argument(
        "--pid", action="store_true",
        help="Show process IDs alongside each VM"
    )
    parser.add_argument(
        "--json", action="store_true",
        help="Output raw data as JSON instead of a tree"
    )
    args = parser.parse_args()

    global USE_COLOR
    if args.no_color:
        USE_COLOR = False

    vms = collect_vms(show_all=args.all)

    if not vms:
        print(colorize("\n  No VMs detected.\n", YELLOW))
        print(
            colorize("  Tip: ", DIM) +
            "Make sure virsh / VBoxManage / vmrun is reachable,\n"
            "  or that a QEMU/VirtualBox process is currently running."
        )
        sys.exit(0)

    # Sort
    key_fn = (lambda v: v.ram_used_mb) if args.sort == "ram" else (lambda v: v.name.lower())
    vms.sort(key=key_fn, reverse=(args.sort == "ram"))

    # JSON output
    if args.json:
        out = []
        for v in vms:
            out.append({
                "name":         v.name,
                "hypervisor":   v.hypervisor,
                "state":        v.state,
                "ram_used_mb":  v.ram_used_mb,
                "ram_total_mb": v.ram_total_mb,
                "pid":          v.pid,
            })
        print(json.dumps(out, indent=2))
        return

    # Group by hypervisor
    groups = {}
    for v in vms:
        groups.setdefault(v.hypervisor, []).append(v)

    # Render
    for line in render_tree(groups, unit=args.unit, show_pid=args.pid):
        print(line)


if __name__ == "__main__":
    main()
