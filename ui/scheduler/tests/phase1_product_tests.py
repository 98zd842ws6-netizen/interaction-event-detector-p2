"""Phase 1 product tests: real-parameter construction, web entry, no GPU.

No Tela, no GPU work. The end-to-end test replaces the child command with a
fake process that writes a small file, so the scheduler pipeline, file route
and status polling are exercised without inference.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
UI = HERE.parent.parent
sys.path.insert(0, str(UI))

import scheduler.gpuscheduler as gs                # noqa: E402
import scheduler.whitelist as wl                   # noqa: E402
from scheduler.models import TaskRequest           # noqa: E402
from scheduler.whitelist import BuiltCommand, ExecChannel  # noqa: E402

RES = []


def rec(name, ok, detail=""):
    RES.append({"name": name, "ok": bool(ok), "detail": str(detail)[:800]})
    print(f"[{'PASS' if ok else 'FAIL'}] {name} :: {detail}", flush=True)


def wait_until(pred, timeout=25.0, interval=0.05):
    end = time.time() + timeout
    while time.time() < end:
        try:
            if pred():
                return True
        except Exception:
            pass
        time.sleep(interval)
    return False


T2V = {
    "checkpoint": "minimax_h3_fl2va_pruned_int8_convrot.safetensors",
    "lora": "anyflow2_h3_t2va_33b_4step_bf16.safetensors:1.0:fold",
    "sampler": "euler", "cfg": 1.0, "shift": "12/3", "steps": 4,
    "spark": "on", "audio": "generate", "vram": "8gb",
    "prompt": "a red fox in snow",
}


def argv_for(params):
    req = TaskRequest(task_type="render", operation="render", params=params)
    return wl.validate_and_build(req).argv


def test_defaults_are_real_spec():
    argv = argv_for(dict(T2V))
    joined = " ".join(argv)
    ok = ("--size 960x544" in joined and "--frames 73" in joined
          and "--steps 4" in joined and "--lora anyflow2_h3_t2va" in joined
          and ":1.0:fold" in joined and "--sampler euler" in joined
          and "--spark on" in joined and "--vram-budget 8gb" in joined)
    rec("P-1 default t2v argv matches server.py real spec", ok,
        " ".join(argv)[:400])


def test_audio_generate_adds_soundscape():
    argv = argv_for(dict(T2V))
    prompt = argv[argv.index("--prompt") + 1]
    ok = ("--audio generate" in " ".join(argv)
          and "overall_soundscape:" in prompt
          and "non_diegetic_music: N/A" in prompt)
    rec("P-2 audio generate appends soundscape prompt (server.py parity)", ok,
        prompt[:200])


def test_no_missing_model_references():
    """Every model path in the argv must exist on disk (preset trap guard)."""
    argv = argv_for(dict(T2V))
    models = Path(UI).parent / "models"
    missing = []
    for i, a in enumerate(argv):
        if a in ("--checkpoint", "--lora") and i + 1 < len(argv):
            name = argv[i + 1].split(":")[0]
            if name == "none":
                continue
            candidates = [models / name, models / "loras" / name,
                          models / "diffusion_models" / name]
            if not any(p.is_file() for p in candidates):
                missing.append(name)
    rec("P-3 argv references only models present on disk", not missing,
        f"missing={missing}")


def test_web_index_and_files(tmpdir):
    """GET / serves the page; GET /files/<mp4> serves the produced asset."""
    orig = gs.validate_and_build
    out_name = "phase1_product_test.mp4"
    out_path = wl.OUTPUTS_DIR / out_name
    wl.OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

    def fake(req):
        code = (
            "import pathlib,time\n"
            f"pathlib.Path(r'{out_path}').write_bytes(b'FAKEMP4')\n"
            "time.sleep(0.3)\n"
        )
        return BuiltCommand(argv=[sys.executable, "-c", code],
                            task_type=req.task_type, operation=req.operation,
                            output_path=str(out_path), channel=ExecChannel.CLI)

    gs.validate_and_build = fake
    s = None
    try:
        s = gs.Scheduler(os.path.join(tmpdir, "p.db"), 0)
        from http.server import ThreadingHTTPServer
        import threading
        handler = type("H", (gs.Handler,), {"scheduler": s})
        srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        s.start()

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            page = r.read().decode("utf-8")
        has_page = ("<textarea id=\"prompt\"" in page and "/api/tasks" in page
                    and "960x544" in page)

        body = json.dumps({"operation": "render",
                           "params": {"prompt": "x"}}).encode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/tasks", data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=5) as r:
            sub = json.loads(r.read().decode())
        aid = sub["attempt_id"]
        done = wait_until(lambda: s.store.get(aid).state == "success", 25)
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/files/{out_name}", timeout=5) as r:
            data = r.read()
        ok = has_page and done and data == b"FAKEMP4"
        rec("P-4 web page + submit + status + file playback route", ok,
            f"page={has_page} done={done} bytes={len(data)}")
        srv.shutdown(); srv.server_close()
    finally:
        gs.validate_and_build = orig
        if s:
            s.shutdown()
        try:
            out_path.unlink()
        except OSError:
            pass


def test_seconds_to_frames_matches_server_rule():
    """Duration is sent as seconds; frames follow server.py's 17k+5 rule."""
    cases = {8.7: 209, 11: 260, 15: 362}
    bad = {}
    for sec, expect in cases.items():
        p = dict(T2V); p["seconds"] = sec
        argv = argv_for(p)
        got = int(argv[argv.index("--frames") + 1])
        if got != expect:
            bad[sec] = (got, expect)
    rec("P-6 seconds -> frames (17k+5) matches server.py", not bad, f"mismatch={bad}")


def test_plan_equals_sent_params():
    """The plan echoed to the page must equal what goes into argv."""
    req = TaskRequest(task_type="render", operation="render",
                      params=dict(T2V, size="544x960", seconds=8.7))
    built = wl.validate_and_build(req)
    argv = built.argv
    size = argv[argv.index("--size") + 1]
    frames = int(argv[argv.index("--frames") + 1])
    plan = built.plan or {}
    ok = (plan.get("size") == size and plan.get("frames") == frames
          and plan.get("width") == 544 and plan.get("height") == 960
          and abs(float(plan.get("duration_s", 0)) - frames / 24.0) < 0.01)
    rec("P-7 page plan == actual tela argv (size/frames/duration)", ok,
        f"plan={plan} argv_size={size} argv_frames={frames}")


def test_invalid_size_is_rejected_not_snapped():
    """Bad sizes must raise a clear error instead of being silently changed."""
    cases = [("960x540", "multiples of 32"),      # 540 not divisible by 32
             ("1920x1088", "too large"),         # area > 1400x1400
             ("2880x512", "aspect ratio")]       # ratio 5.6:1, area ok
    results = {}
    for size, expect in cases:
        try:
            argv_for(dict(T2V, size=size))
            results[size] = "accepted"
        except Exception as exc:
            msg = str(exc)
            results[size] = "ok" if expect in msg else msg
    rec("P-8 invalid size rejected with explicit error (no silent snap)",
        all(v == "ok" for v in results.values()), f"{results}")


def test_page_markers():
    """The page must carry the workstation UI, duration risks and orientation."""
    page = gs.INDEX_HTML
    need = {
        "dark background": "--bg:#0f1115",
        "orientation toggle": 'data-o="portrait"',
        "custom width": 'id="w"',
        "custom height": 'id="h"',
        "duration 8.7": 'data-sec="8.7"',
        "duration 11 risk": 'data-sec="11"',
        "duration 15 disabled": 'data-sec="15" aria-pressed="false" disabled',
        "duration 60 disabled": 'data-sec="60" aria-pressed="false" disabled',
        "big preview stage": 'class="stage"',
        "responsive grid": "max-width:900px",
        "real params": "anyflow2_h3_t2va_33b_4step_bf16.safetensors:1.0:fold",
        "frames rule in js": "17*k+5",
    }
    missing = [k for k, v in need.items() if v not in page]
    rec("P-9 page contains workstation UI + duration risk options",
        not missing, f"missing={missing}")


def test_browser_open_only_for_own_service():
    """Auto-open must not fire when the port belongs to another service."""
    import webbrowser
    from unittest import mock
    opened = []
    real_urlopen = gs.urllib.request.urlopen

    class FakeResp:
        def __init__(self, payload):
            self.payload = payload.encode()
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return self.payload

    with mock.patch.object(webbrowser, "open", lambda u: opened.append(u)), \
         mock.patch.object(gs.urllib.request, "urlopen",
                           lambda url, timeout=1.0: FakeResp(
                               json.dumps({"ok": True, "service": "other-app"}))):
        gs._open_browser_when_ready("127.0.0.1", 9, timeout=0.6)
    foreign = list(opened)
    opened.clear()
    with mock.patch.object(webbrowser, "open", lambda u: opened.append(u)), \
         mock.patch.object(gs.urllib.request, "urlopen",
                           lambda url, timeout=1.0: FakeResp(
                               json.dumps({"ok": True, "service": "gpu-scheduler"}))):
        gs._open_browser_when_ready("127.0.0.1", 9, timeout=0.6)
    ours = list(opened)
    rec("P-10 browser auto-open only after OUR /health answers",
        not foreign and ours == ["http://127.0.0.1:9/"],
        f"foreign={foreign} ours={ours}")


OLD = {"ui/server.py": "cc58724efb6ea601935bca801d5218a7aed578d111e4ffe9c56504e41bb22ad3",
       "ui/longjob.py": "ae67ec66a4df3efe9b40bc51536977c314b869174e7f86eb4084f4c279fbbf7d",
       "ui/refjob.py": "97dd0728d52e502d520cf227549a004599e83a8226f991a6064380061f028fa5",
       "ui/windowjob.py": "54592d4fc2ca13eaeafa30b225292030726dfad50b18ec285b8997f7fbdfab24",
       "ui/colorjob.py": "3404e136af8926e6ffd7cdbceabacd54486d42b98cd27389dd940c07af8fed4a"}


def test_old_services_unchanged():
    root = Path(UI).parent
    bad = []
    for rel, expect in OLD.items():
        h = hashlib.sha256((root / rel).read_bytes()).hexdigest()
        if h != expect:
            bad.append(rel)
    rec("P-5 old five services untouched (rollback path intact)", not bad,
        f"changed={bad}")


def main():
    print("=" * 74)
    print("PHASE 1 PRODUCT TESTS (no GPU, no Tela)")
    print("=" * 74)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        for fn in (test_defaults_are_real_spec, test_audio_generate_adds_soundscape,
                   test_no_missing_model_references,
                   test_seconds_to_frames_matches_server_rule,
                   test_plan_equals_sent_params,
                   test_invalid_size_is_rejected_not_snapped,
                   test_page_markers,
                   test_browser_open_only_for_own_service,
                   lambda: test_web_index_and_files(td),
                   test_old_services_unchanged):
            try:
                fn()
            except Exception as exc:
                import traceback
                traceback.print_exc()
                rec(getattr(fn, "__name__", "fn"), False,
                    f"EXCEPTION {type(exc).__name__}: {exc}")
    p = sum(1 for x in RES if x["ok"])
    print("=" * 74)
    print(f"PHASE1 PRODUCT SUMMARY {p}/{len(RES)} passed")
    (HERE / "phase1_product_results.json").write_text(
        json.dumps(RES, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if p == len(RES) else 1


if __name__ == "__main__":
    raise SystemExit(main())
