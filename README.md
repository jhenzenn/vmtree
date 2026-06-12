# vmtree

A lightweight CLI utility that displays running virtual machines and their RAM usage as a coloured tree, grouped by hypervisor.

```
┌─ VM RAM Tree ───────────────────────────────────────────────
├── KVM/QEMU  (2 VMs)  total used: 3072 MB
│   ├── debian-dev  ● running
│   │   RAM used:  1536 MB / 2048 MB  [████████████░░░░░░░░] 75%
│   └── ubuntu-test  ● running
│       RAM used:  1536 MB / 4096 MB  [███████░░░░░░░░░░░░░] 38%
└── VirtualBox  (1 VM)  total used: 512 MB
    └── win10-qa  ● running
        RAM used:  512 MB / 1024 MB  [██████████░░░░░░░░░░] 50%

──────────────────────────────────────────────────────────────
  VMs found:   3
  VM RAM used: 3584 MB
  Host RAM:    11200 MB / 16384 MB  [█████████████░░░░░░░] 68%
```

## Requirements

- Python 3.6+
- [`psutil`](https://pypi.org/project/psutil/)

```bash
pip install psutil
```

At least one supported hypervisor must be installed and accessible in your `PATH`. If no hypervisor CLI is found, vmtree falls back to process scanning automatically.

## Supported Hypervisors

| Hypervisor | Detection method |
|---|---|
| KVM/QEMU | `virsh` + live balloon stats via `dommemstat` |
| VirtualBox | `VBoxManage` |
| VMware Workstation/Fusion | `vmrun` + `.vmx` file parsing |
| Fallback | Process scan via `psutil` (no CLI required) |

## Installation

Clone the repo and install the dependency:

```bash
git clone https://github.com/jhenzenn/vmtree.git
cd vmtree
pip install psutil
```

To make it available system-wide as a `vmtree` command:

```bash
chmod +x vmtree.py
sudo mv vmtree.py /usr/local/bin/vmtree
```

## Usage

```bash
python vmtree.py [options]
```

| Option | Description |
|---|---|
| `--all` | Include stopped and paused VMs (where supported) |
| `--sort {name,ram}` | Sort VMs by name or RAM usage — default: `name` |
| `--unit {mb,gb}` | Display RAM in MB or GB — default: `mb` |
| `--no-color` | Plain text output, useful for piping or logging |
| `--pid` | Show the host process ID alongside each VM |
| `--json` | Output raw data as JSON instead of a tree |

### Examples

```bash
# Basic view — running VMs only
python vmtree.py

# Include stopped VMs
python vmtree.py --all

# Sort by highest RAM consumer first
python vmtree.py --sort ram

# Display RAM in gigabytes
python vmtree.py --unit gb

# Plain output for logging
python vmtree.py --no-color >> vms.log

# Machine-readable JSON
python vmtree.py --json | jq '.[] | {name, ram_used_mb}'
```

## License

MIT
