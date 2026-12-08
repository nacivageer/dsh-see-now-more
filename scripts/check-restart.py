"""check-restart.py — 「重启 DSH」编排的验收脚本（2026-11-27，`0.1.1-more.39`）。

**不动真 DSH**：拿一个假的"应用"跑完整条链路 —— 读 host.json → 杀 → 等进程消失 →
拉起 → 轮询新 host.json。测的是编排，不是 Electron。

拓扑按真机摆：

    假应用（= Electron 主进程）
      └── 假 Host（= 桌面端 Host，host.json 的 hostPid）
            └── 假窗口（detached，重启时必须活下来）

最后这层是重点：**重启不能把窗口自己杀掉**，否则"关掉旧的、拉起新的"只做一半。
所以杀进程一律按 pid、不带 `/T`。

    python scripts/check-restart.py

退出码 0 = 全过；1 = 有断言失败；2 = 环境跑不起来。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "examples" / "floating-chat"))

import host_restart as hr  # noqa: E402

PY = sys.executable

# 假 Host：拉起一个 detached 的"窗口"，把它的 pid 写下来，然后睡
FAKE_HOST = r"""
import subprocess, sys, time
from pathlib import Path
see = Path(sys.argv[1])
flags = 0x00000008 if sys.platform == "win32" else 0   # DETACHED_PROCESS
win = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(180)"], creationflags=flags)
(see / "survivor.pid").write_text(str(win.pid), encoding="utf-8")
time.sleep(180)
"""

# 假应用：Host 是它的子进程；它把两边 pid 写进 host.json
FAKE_APP = r"""
import json, os, subprocess, sys, time
from pathlib import Path
see = Path(sys.argv[1]); gen = sys.argv[2]
host = subprocess.Popen([sys.executable, "-c", sys.argv[3], str(see)])
rec = {
    "v": 1, "at": int(time.time() * 1000), "exe": sys.executable,
    "appPid": os.getpid(), "hostPid": host.pid, "cwd": os.getcwd(),
    "version": "fake-" + gen, "poison": ["ELECTRON_RUN_AS_NODE"],
    "argv": [sys.executable, "fake"], "env": {},
}
tmp = see / "host.json.tmp"
tmp.write_text(json.dumps(rec), encoding="utf-8")
os.replace(tmp, see / "host.json")
time.sleep(180)
"""

FAILED = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + (f" — {detail}" if detail else ""), flush=True)
    if not cond:
        FAILED.append(name)


def wait_for(pred, timeout=20.0, poll=0.1):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(poll)
    return None


def profile_copy_dir() -> Path:
    home = Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh")
    profile = os.environ.get("DSH_PROFILE") or "desktop"
    return home / "profiles" / profile / "node_modules" / "dsh-see-now-more"


def check_copy_sync() -> None:
    """profile 里的副本与源码是不是逐字节一致。

    2026-12-04 踩过：改完 `src/` 忘了 `install-dev`，重启后跑的还是旧副本 —— 回执照投、
    轮换照念，现象看起来全对，真机验证等于白做。版本号不变时 `install-dev --check`
    也只会说「版本一致」，挡不住这种。

    没装副本不算失败（可能是刚 clone / 没配 profile），但会明说跳过。
    """
    copy = profile_copy_dir()
    if not copy.is_dir():
        print(f"SKIP  副本同步：没装（{copy}）", flush=True)
        return
    repo = ROOT
    pairs = [(repo / "package.json", copy / "package.json"),
             (repo / "dsh.plugin.json", copy / "dsh.plugin.json")]
    src = repo / "src"
    for p in sorted(list(src.glob("*.js")) + list(src.glob("*.mjs"))):
        pairs.append((p, copy / "src" / p.name))
    bad = []
    for rp, cp in pairs:
        try:
            if not cp.is_file() or rp.read_bytes() != cp.read_bytes():
                bad.append(str(rp.relative_to(repo)))
        except OSError as exc:
            bad.append(f"{rp.relative_to(repo)}（读不了：{exc}）")
    # 副本里多出来的旧文件也算不一致：删掉的文件会继续被 require 到
    extra = []
    csrc = copy / "src"
    if csrc.is_dir():
        keep = {p.name for p in src.glob("*.js")} | {p.name for p in src.glob("*.mjs")}
        extra = [f"src/{p.name}" for p in csrc.iterdir() if p.is_file() and p.name not in keep]
    check("副本同步：源码与 profile 逐字节一致", not bad and not extra,
          "不一致：" + "、".join(bad + extra) + "（先 node scripts/install-dev.mjs 再重启）"
          if (bad or extra) else "")


def read_host(see: Path) -> dict:
    try:
        return json.loads((see / "host.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def read_pid(path: Path) -> int:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except Exception:
        return 0


def start_fake(see: Path, gen: str) -> dict:
    p = subprocess.Popen([PY, "-c", FAKE_APP, str(see), gen, FAKE_HOST],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rec = wait_for(lambda: (read_host(see) if read_host(see).get("appPid") == p.pid else None), 20)
    if not rec:
        p.kill()
        raise RuntimeError(f"假应用（{gen}）没有写出 host.json")
    win = wait_for(lambda: read_pid(see / "survivor.pid") or None, 10) or 0
    return {**rec, "survivor": win}


def cleanup(see: Path) -> None:
    rec = read_host(see)
    for pid in (read_pid(see / "survivor.pid"), rec.get("hostPid"), rec.get("appPid")):
        if isinstance(pid, int) and pid > 0:
            hr.kill_pid(pid)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="see-restart-"))
    print(f"临时目录：{tmp}")
    try:
        # --- 0：副本同步（真机验证前的闸；改完 src/ 没 install-dev 就红）--------
        check_copy_sync()

        # --- 0.1：排队提示文案（纯函数，不动进程、不碰 DSH）----------------------
        same = hr.restart_queue_notice("session-1c2d9e54-aaaa", "session-1c2d9e54-aaaa", "记录收尾")
        other = hr.restart_queue_notice("session-c8c2d4e7-bbbb", "session-1c2d9e54-aaaa", "预设播报")
        none = hr.restart_queue_notice("", "session-1c2d9e54-aaaa")
        check("排队提示：本会话标出标题与会话号",
              "本会话" in same and "1c2d9e54" in same and "记录收尾" in same, same)
        check("排队提示：声明回执带「继续刚才没做完的事」",
              "继续刚才没做完的事" in same and "继续刚才没做完的事" in other)
        check("排队提示：别的会话标成「不是本会话」，不冒充本会话",
              "不是本会话" in other and "本会话（" not in other, other)
        check("排队提示：没有发起会话时不编一个会话出来",
              "没有发起会话" in none and "1c2d9e54" not in none, none)
        check("排队提示：没有标题就退回短 id",
              "c8c2d4e7" in hr.restart_queue_notice("session-c8c2d4e7-cccc", "", ""))
        check("排队提示：不说「我继续」", "我继续" not in (same + other + none))
        wsrc = (ROOT / "examples" / "floating-chat" / "window.py").read_text(encoding="utf-8")
        check("接线：窗的排队提示走 restart_queue_notice", "restart_queue_notice(" in wsrc)
        check("接线：旧的笼统文案已经不在", "收到会话里的调度请求" not in wsrc)
        check("接线：窗启动时接管 waiting-idle（关窗再开不丢排队）",
              'str(it0.get("phase")) == "waiting-idle"' in wsrc and 'it0["phase"] = "queued"' in wsrc)
        hrsrc = (ROOT / "examples" / "floating-chat" / "host_restart.py").read_text(encoding="utf-8")
        check("接线：取消按钮文案在窗里", "取消重启排队" in wsrc)
        check("接线：窗按钮先写 queued", '"phase": "queued"' in wsrc)
        check("接线：取消写 cancelled", '"phase": "cancelled"' in wsrc)
        check("接线：等待循环检查取消", "restart_cancelled(see)" in hrsrc)
        check("接线：killing 前复查取消", hrsrc.count("restart_cancelled(see)") >= 2)
        check("接线：排队中关窗先确认",
              "是否确认关闭？" in wsrc and "_show_restart_close_confirm" in wsrc)
        check("接线：确认后不递归", "_close_confirmed" in wsrc)

        # --- 1：正常一轮（+ 窗口活下来 + 环境干净） ---------------------------
        old = start_fake(tmp, "1")
        print(f"旧：app {old['appPid']} / host {old['hostPid']} / 窗口 {old.get('survivor')}")
        said = []
        speak_seen = []
        res = hr.perform_restart(
            see=tmp, spawn_cmd=[PY, "-c", FAKE_APP, str(tmp), "2", FAKE_HOST],
            wait_idle=False, kill_timeout=4, back_timeout=30, notify=said.append,
            speak=lambda: speak_seen.append(hr.pid_alive(old["appPid"])),
            log=lambda m: print("  · " + m),
        )
        check("正常一轮：返回 ok", res.get("ok") is True, str(res.get("reason") or res.get("phase")))
        gone = wait_for(lambda: not hr.pid_alive(old["appPid"]) and not hr.pid_alive(old["hostPid"]), 10)
        check("正常一轮：旧 app 与旧 host 都已消失", bool(gone))
        check("正常一轮：窗口（detached 子进程）活下来了", hr.pid_alive(old.get("survivor") or 0),
              f"pid={old.get('survivor')}")
        new = read_host(tmp)
        check("正常一轮：新 host.json 的 pid 变了",
              bool(new.get("appPid")) and new.get("appPid") != old.get("appPid")
              and new.get("hostPid") != old.get("hostPid"))
        check("正常一轮：新版本号来自新一轮", str(new.get("version")) == "fake-2", str(new.get("version")))
        intent = hr.read_json(tmp / "restart.json") or {}
        check("正常一轮：相位停在 launched（done 留给插件）", intent.get("phase") == "launched",
              str(intent.get("phase")))
        check("正常一轮：窗口报了开始与拉起",
              any("关掉旧进程" in s for s in said) and any("已拉起" in s for s in said))
        check("告别播报：旧进程退掉之后才播（一次）", speak_seen == [False], str(speak_seen))
        check("干净环境：ELECTRON_RUN_AS_NODE 被剥掉",
              "ELECTRON_RUN_AS_NODE" not in hr.clean_env({"ELECTRON_RUN_AS_NODE": "1", "PATH": "x"}))
        cleanup(tmp)
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)

        # --- 2：坏坐标（appPid 已死）------------------------------------------
        dead = subprocess.Popen([PY, "-c", "import time; time.sleep(0.1)"])
        dead.wait()
        hr.write_json(tmp / "host.json", {
            "v": 1, "at": int(time.time() * 1000), "exe": PY,
            "appPid": dead.pid, "hostPid": None, "cwd": str(tmp), "version": "ghost",
        })
        bystander = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
        spoke = []
        try:
            res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", "pass"], wait_idle=False,
                                     back_timeout=5, log=lambda _m: None, notify=lambda _t: None,
                                     speak=lambda: spoke.append(1))
            check("坏坐标：拒绝并说明原因",
                  res.get("ok") is False and "appPid" in str(res.get("reason")), str(res.get("reason")))
            check("坏坐标：没有误杀别的进程", hr.pid_alive(bystander.pid))
            check("坏坐标：不播告别", spoke == [], str(spoke))
        finally:
            bystander.kill()
        for f in ("host.json", "restart.json"):
            (tmp / f).unlink(missing_ok=True)

        # --- 3：新进程起不来 ---------------------------------------------------
        app = start_fake(tmp, "3")
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", "pass"], wait_idle=False,
                                 kill_timeout=4, back_timeout=4,
                                 log=lambda _m: None, notify=lambda _t: None)
        check("起不来：4 秒内判失败，不卡死", res.get("ok") is False and res.get("reason") == "host-not-back",
              str(res.get("reason")))
        check("起不来：旧进程已被收掉（DSH 确实被关了）", not hr.pid_alive(app["appPid"]))
        check("起不来：窗口仍在（它可以再点一次）", hr.pid_alive(app.get("survivor") or 0))
        intent = hr.read_json(tmp / "restart.json") or {}
        check("起不来：相位是 failed 且带原因",
              intent.get("phase") == "failed" and bool(intent.get("reason")), str(intent.get("reason")))

        # --- 4：等空闲 ---------------------------------------------------------
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)
        app = start_fake(tmp, "4")
        hr.write_json(tmp / "turn-state.json", {
            "session-x": {"state": "running", "startedAt": int(time.time() * 1000)},
        })
        t0 = time.time()
        spoke = []
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", "pass"], wait_idle=True,
                                 wait_idle_sec=2, kill_timeout=4, back_timeout=3,
                                 log=lambda _m: None, notify=lambda _t: None,
                                 speak=lambda: spoke.append(1))
        check("等空闲：超时就放弃，不动进程",
              res.get("ok") is False and res.get("reason") == "wait-idle-timeout", str(res.get("reason")))
        check("等空闲：旧进程没被动过", hr.pid_alive(app["appPid"]), f"{time.time() - t0:.1f}s")
        check("等空闲：没杀进程就不播告别", spoke == [], str(spoke))
        (tmp / "turn-state.json").unlink(missing_ok=True)
        cleanup(tmp)

        # --- 5：排队（不设上限）→ 回合结束后自己动手 ---------------------------
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)
        app = start_fake(tmp, "5")
        hr.write_json(tmp / "turn-state.json", {
            "session-y": {"state": "running", "startedAt": int(time.time() * 1000)},
        })
        seen_phases = []

        def _sample():
            while time.time() - t0 < 10:
                it = hr.read_json(tmp / "restart.json") or {}
                ph = it.get("phase")
                if ph and (not seen_phases or seen_phases[-1] != ph):
                    seen_phases.append(ph)
                time.sleep(0.15)

        sampler = threading.Thread(target=_sample, daemon=True)
        sampler.start()

        def _clear_turn():
            time.sleep(2.0)
            (tmp / "turn-state.json").unlink(missing_ok=True)

        threading.Thread(target=_clear_turn, daemon=True).start()
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", FAKE_APP, str(tmp), "6", FAKE_HOST],
                                 wait_idle=True, wait_idle_sec=None, kill_timeout=4, back_timeout=20,
                                 log=lambda _m: None, notify=lambda _t: None)
        check("排队：不设上限时等到回合结束就动手", res.get("ok") is True, str(res.get("reason")))
        check("排队：等待期间相位被记成 waiting-idle", "waiting-idle" in seen_phases, "/".join(seen_phases))
        check("排队：新版本号是排队之后那一轮", str(read_host(tmp).get("version")) == "fake-6",
              str(read_host(tmp).get("version")))
        cleanup(tmp)

        # --- 6：旧版插件（不写 host.json）→ 进程起来了就不能报失败 -----------------
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)
        app = start_fake(tmp, "7")
        said = []
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", "import time; time.sleep(30)"],
                                 wait_idle=False, kill_timeout=4, back_timeout=3,
                                 log=lambda _m: None, notify=said.append)
        check("旧版插件：不报失败（进程起来了就是起来了）", res.get("ok") is True, str(res.get("reason")))
        check("旧版插件：相位是 degraded 且说明了原因",
              res.get("phase") == "degraded" and "旧版" in res.get("text", ""), str(res.get("phase")))
        check("旧版插件：窗口报了「没法自核」", any("没法自核" in s for s in said), " / ".join(said[-1:]))
        intent = hr.read_json(tmp / "restart.json") or {}
        check("旧版插件：相位写 launched-legacy（插件不会误当重启完成）",
              intent.get("phase") == "launched-legacy", str(intent.get("phase")))
        cleanup(tmp)

        # --- 7：模型排的请求（by=agent）→ 执行时沿用发起方 ----------------
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)
        app = start_fake(tmp, "7")
        queued_at = hr.now_ms()
        hr.write_json(tmp / "restart.json", {
            "v": 1, "at": queued_at, "by": "agent", "phase": "queued", "session": "s-x",
        })
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", FAKE_APP, str(tmp), "8", FAKE_HOST],
                                 wait_idle=False, kill_timeout=4, back_timeout=20,
                                 log=lambda _m: None, notify=lambda _t: None)
        intent = hr.read_json(tmp / "restart.json") or {}
        check("会话排队：执行时沿用 by=agent", intent.get("by") == "agent", str(intent.get("by")))
        check("会话排队：queuedAt 留着（回执能说清排了多久）", intent.get("queuedAt") == queued_at,
              str(intent.get("queuedAt")))
        check("会话排队：发起会话带进回执", intent.get("session") == "s-x",
              str(intent.get("session")))
        check("会话排队：这一轮仍然真的重启了", res.get("ok") is True, str(res.get("reason")))
        cleanup(tmp)

        # --- 7.5：窗自己点的重启：不继承上一份 done 的会话 --------------------
        for f in ("host.json", "restart.json", "survivor.pid"):
            (tmp / f).unlink(missing_ok=True)
        app = start_fake(tmp, "75")
        hr.write_json(tmp / "restart.json", {
            "v": 1, "at": 1, "by": "agent", "phase": "done", "session": "s-old",
        })
        res = hr.perform_restart(see=tmp, spawn_cmd=[PY, "-c", FAKE_APP, str(tmp), "76", FAKE_HOST],
                                 wait_idle=False, kill_timeout=4, back_timeout=20,
                                 log=lambda _m: None, notify=lambda _t: None)
        intent = hr.read_json(tmp / "restart.json") or {}
        check("窗发起：不继承上一份 done 的会话", "session" not in intent,
              str(intent.get("session")))
        check("窗发起：by 是 window", intent.get("by") == "window", str(intent.get("by")))
        check("窗发起：这一轮仍然真的重启了", res.get("ok") is True, str(res.get("reason")))
        cleanup(tmp)

        # --- 8：重启告别的开关与缓存判据（纯函数，不碰进程）-------------------
        check("告别开关：缺省开", hr.restart_bye_enabled({}) is True)
        check("告别开关：null 关", hr.restart_bye_enabled({"restartBye": None}) is False)
        check("告别开关：false 关", hr.restart_bye_enabled({"restartBye": False}) is False)
        check("告别开关：空串关", hr.restart_bye_enabled({"restartBye": "   "}) is False)
        check("告别开关：字符串开", hr.restart_bye_enabled({"restartBye": "等我回来"}) is True)
        check("告别开关：类型写错按开", hr.restart_bye_enabled({"restartBye": 123}) is True)
        check("告别缓存：没有 wav 时返回 None", hr.restart_bye_wav(tmp) is None)
        wav = tmp / hr.BYE_FILE
        wav.write_bytes(b"\0" * 2048)
        check("告别缓存：正常大小可用", hr.restart_bye_wav(tmp) == wav)
        wav.write_bytes(b"\0" * 10)
        check("告别缓存：太小的当没有", hr.restart_bye_wav(tmp) is None)
        wav.unlink(missing_ok=True)

        # --- 9：告别缓存与当前声音档的匹配（切完档立刻重启时，窗靠它决定等不等） ---
        bye_home = tmp / "bye-home"
        (bye_home / "see-now").mkdir(parents=True, exist_ok=True)
        hr.write_json(bye_home / "voice.json", {})
        check("告别匹配：没配声音 → 放行（不拖慢重启）",
              hr.bye_matches_voice(bye_home / "see-now") is True)
        hr.write_json(bye_home / "voice.json", {"adapter": "C:/a/voice-edge.mjs"})
        # 指纹段序 = 版本|台词|声音签名(以适配器路径开头)|变体|pid —— 窗按 split("|")[2] 取
        hr.write_json(bye_home / "see-now" / "restart-bye.json",
                      {"fingerprint": "4|x|C:/a/voice-edge.mjs|none|live|1234"})
        check("告别匹配：同一档 → 匹配", hr.bye_matches_voice(bye_home / "see-now") is True)
        hr.write_json(bye_home / "see-now" / "restart-bye.json",
                      {"fingerprint": "4|x|C:/a/voice-sapi.mjs|none|live|1234"})
        check("告别匹配：换了一档 → 不匹配", hr.bye_matches_voice(bye_home / "see-now") is False)
        (bye_home / "see-now" / "restart-bye.json").unlink(missing_ok=True)
        check("告别匹配：还没生成缓存 → 不匹配（等宿主生成）",
              hr.bye_matches_voice(bye_home / "see-now") is False)
    except Exception as e:  # noqa: BLE001
        print(f"ERROR {type(e).__name__}: {e}")
        cleanup(tmp)
        return 2
    finally:
        cleanup(tmp)
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 条：{'；'.join(FAILED)}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
