---
name: robot-field-ops
description: >-
  Operate safely across ROS2 workspaces, Docker containers, WSL/Windows boundaries, SSH robot targets, and live hardware verification paths.
  Use when deploying to robots, debugging ROS2 nodes/topics/TF/rviz2, running WSL-from-Windows commands, or diagnosing SSH/network/systemd issues.
  Do not use for pure web/document tasks unrelated to robotics, WSL, or remote targets.
---

# Robot, ROS2 & WSL Field Operations

## 작업별 추론 강도

- Astra를 직접 위임하면 `target.options.reasoningEffort`를 지정한다. 토픽·파라미터 조회, 단순 테스트, 작은 후속은 `medium`, 로봇 동작 구현은 `high`다. 프로젝트명이나 재시도 횟수로 높이지 않는다. 일반 진단과 대량 로그 분석은 Neon, 일반 구현은 Sonnet이 맡는다.
- TF 변환 순서, 센서 시각 동기화와 좌표 계약이 서로 영향을 주는 진단은 `xhigh`를 선택하고 이유를 한 줄로 설명한다. 시스템 전체를 다루는 최난제에만 사용자 요청이나 승인을 받고 `max`·`ultra`를 검토한다.
- `persistent`는 사용자가 요청하거나 승인하고, 완료 조건에 따라 오프라인 rosbag 재생이나 시뮬레이션으로 스스로 반복 검증할 수 있는 장기 과제에 한한다. 주행 영향은 다른 계열이 독립 검증한다. 실기기 주행·배포는 별도로 승인받는다.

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
