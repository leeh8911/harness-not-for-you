---
name: robot-field-ops
description: >-
  Operate safely across ROS2 workspaces, Docker containers, WSL/Windows boundaries, SSH robot targets, and live hardware verification paths.
  Use when deploying to robots, debugging ROS2 nodes/topics/TF/rviz2, running WSL-from-Windows commands, or diagnosing SSH/network/systemd issues.
  Do not use for pure web/document tasks unrelated to robotics, WSL, or remote targets.
---

# Robot, ROS2 & WSL Field Operations

## 1. Windows <-> WSL & Shell Safety

- On Windows hosts targeting WSL, avoid fragile nested quoting in `wsl bash -c "..."`. Pipe scripts over stdin (`@' ... '@ | wsl -- python3 -` or `bash -s`) or execute a script file.
- Prefer existing workspace/deploy scripts over ad-hoc command chains, and print the exact command before running impactful operations.

## 2. Remote Target & Network Boundaries

- **Read-only checks allowed freely**: `ros2 node/topic/service list`, `ros2 topic hz/info`, `systemctl status`, `journalctl`, log reads, `git status`.
- **Require explicit user approval with clear rationale first**:
  - Switching network interfaces/routes/SSIDs (e.g., deployment network vs direct network)
  - Modifying remote `systemd` units, udev rules, `/etc/*`, or persistent deployment targets
  - Full clean rebuilds (`rm -rf build install log`) that incur long compile times
- Never hardcode or echo SSH/sudo passwords in commands, scripts, or logs.

## 3. ROS2 Runtime Verification Checklist

Before declaring a ROS2 or robot change complete:
1. **Environment sourced**: Verify `ROS_DISTRO`, `ROS_DOMAIN_ID`, RMW implementation, and workspace overlay (`install/setup.bash`)—never assume `ros2` is on default non-login SSH `PATH`.
2. **Process alive**: Confirm target nodes stay up (not crash-looping).
3. **Data path live**: Check topic publication, actual Hz, TF tree/frame names (`fixed_frame`), and QoS compatibility when data is missing in `rviz2` or downstream nodes.
4. **No unsupported safety clamps**: Confirm no unrequested numeric limits or extra guards block nominal motion.
