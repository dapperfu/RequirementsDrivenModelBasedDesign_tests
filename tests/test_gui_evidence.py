"""Screenshots and 10 s videos from the SIL GUI tools, two side by side.

  devkit-mpc5744p-sil + xcp-client : calibration transition seen on both
  periscope (lldb GUI) + devkit-sil: source-level step-through
  periscope --screenshots          : PNG of every tab at a breakpoint

Window titles are matched by regex; change TITLES when a tool renames its
window.
"""
from __future__ import annotations

import time

import pytest

from conftest import need_artifact, need_tool
from sil import screen, xcp_backends
from sil.config import CFG
from sil.signals import names as signal_names

pytestmark = pytest.mark.gui

TITLES = {"devkit": "^DEVKIT-MPC5744P", "xcp": "^xcp-client", "periscope": "^Periscope"}


@pytest.fixture
def scr():
    missing = screen.available()
    if missing:
        pytest.skip(f"missing tools for GUI evidence: {missing}")
    with screen.Screen() as s:
        yield s


def devkit_toml(path, elf, iface, a2l, extra=""):
    path.write_text(
        f'[sim]\nelf = "{elf}"\ncan = "{iface}"\nspeed = 1.0\n'
        f'[calibration]\na2l = "{a2l}"\ncmd_id = {CFG.xcp_cmd_id}\nres_id = {CFG.xcp_res_id}\n'
        f'[plot]\nshow = true\nwindow = 10.0\n{extra}')
    return path


def test_gui_devkit_and_xcp_client(scr, elf, a2l_path, can_iface, can_rec, evidence):
    need_tool(CFG.devkit_sil, "devkit-mpc5744p-sil")
    need_tool(CFG.xcp_client, "xcp-client")
    cfg = devkit_toml(evidence.dir / "devkit.toml", elf, can_iface, a2l_path)
    scr.launch([str(CFG.devkit_sil), str(cfg)], evidence.dir / "devkit.log", TITLES["devkit"], 30)
    scr.launch([str(CFG.xcp_client), "--a2l", str(a2l_path), "--transport", "socketcan",
                "--target", can_iface, "--cto-id", hex(CFG.xcp_cmd_id),
                "--dto-id", hex(CFG.xcp_res_id), "--connect"],
               evidence.dir / "xcp-client.log", TITLES["xcp"], 30)
    scr.tile([TITLES["devkit"], TITLES["xcp"]])
    time.sleep(3)
    evidence.image(scr.screenshot(evidence.dir / "before.png"), "devkit-sil (left) and xcp-client (right), defaults")
    can_rec.mark("calibration change")
    video = evidence.dir / "rgb_mode_transition.webm"
    rec = scr.record(video, CFG.video_seconds)
    time.sleep(2)
    # transition: RGB mode 0 -> 1 -> 2 written by a third master while both GUIs watch
    master = xcp_backends.make("xcp_tools", xcp_backends.Target(can_iface))
    master.connect()
    import xcp_tools
    a2l = xcp_tools.A2l.from_file(str(a2l_path))
    mode = signal_names()["rgb"]["mode"]
    if mode in a2l:
        o = a2l.get(mode)
        for v in (1, 2):
            master.write(o["address"], bytes([v]).rjust(o["length"], b"\0"))
            time.sleep(3)
    master.close()
    rec.wait()
    evidence.image(scr.screenshot(evidence.dir / "after.png"), "After the RGB mode transition")
    evidence.video(video, f"{CFG.video_seconds:.0f} s: RGB mode 0→1→2 seen in devkit-sil and xcp-client")


def test_gui_periscope_step_through(scr, elf, can_iface, evidence):
    need_tool(CFG.periscope, "periscope")
    need_tool(CFG.devkit_sil, "devkit-mpc5744p-sil")
    build = elf.parent
    port = CFG.gdb_base_port + 500
    cfg = devkit_toml(evidence.dir / "devkit.toml", elf, can_iface,
                      CFG.a2l if CFG.a2l.is_file() else elf.with_suffix(".a2l"))
    cfg.write_text(cfg.read_text().replace("speed = 1.0", f"speed = 1.0\ngdb = {port}"))
    scr.launch([str(CFG.devkit_sil), str(cfg)], evidence.dir / "devkit.log", TITLES["devkit"], 30)
    scr.launch([str(CFG.periscope), str(build)], evidence.dir / "periscope.log", TITLES["periscope"], 30)
    scr.tile([TITLES["periscope"], TITLES["devkit"]])
    time.sleep(3)
    # periscope connects through Session > Connect… (no CLI flag yet,
    # docs/sil-tool-change-requests.md #16); keys F9/F5/F10 drive the session
    video = evidence.dir / "step_through.webm"
    rec = scr.record(video, CFG.video_seconds)
    scr.key(TITLES["periscope"], "F5")
    time.sleep(2)
    evidence.image(scr.screenshot(evidence.dir / "break.png"), "periscope at the breakpoint (left), devkit-sil (right)")
    for _ in range(8):
        scr.key(TITLES["periscope"], "F10")
        time.sleep(0.8)
    rec.wait()
    evidence.image(scr.screenshot(evidence.dir / "stepped.png"), "periscope after eight step-overs")
    evidence.video(video, f"{CFG.video_seconds:.0f} s: source-level step-through in periscope")


def test_gui_periscope_tab_screenshots(scr, elf, evidence):
    need_tool(CFG.periscope, "periscope")
    out = evidence.dir / "tabs"
    out.mkdir()
    brk = signal_names()["debug"]["source_break"]
    if not (elf.parent / brk.split(":")[0]).is_file():
        pytest.skip(f"set [debug] source_break in signals.toml to a source line in {elf.parent}")
    import subprocess
    subprocess.run([str(CFG.periscope), str(elf.parent), "--screenshots", str(out), "--break", brk],
                   env=scr.env, timeout=180, check=True)
    shots = sorted(out.glob("*.png"))
    assert shots, "periscope wrote no screenshots"
    for p in shots:
        evidence.image(p, f"periscope tab {p.stem} at {brk}")
