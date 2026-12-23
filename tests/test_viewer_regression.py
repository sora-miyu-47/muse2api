"""视频查看器回归（轻量、离线、无浏览器/网络/账号）。

覆盖 2026-12 线上临时版本暴露的几个问题：
  * 百分号：JS 模板里出现 100% / 正则 % 时，Python % 格式化会抛 ValueError；
  * 媒体触发器：点击要优先命中 [data-hatch-thread-media]，而不是包住封面的按钮；
  * 时长未知：readyState>=2 但 duration 为 NaN/Infinity 时不得把视频拒收；
  * 拒收头像/旧源：聊天缩略图、aria-hidden、侧栏历史预览和 stale 源都不算成品；
  * 大原片等待：首轮 25s 没等到且查看器仍开时延长一次到最多 60s，且不越过任务剩余时间。

JS 断言用 node + 极简 DOM 桩真实执行查看器脚本（不做语法层假测）。
用法：py -3 tests/test_viewer_regression.py
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
spec = importlib.util.spec_from_file_location("muse_engine_viewer_regression", ROOT / "engine.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
ENGINE = module.MuseEngine
checks = 0


def ok(cond, label):
    global checks
    assert cond, label
    checks += 1
    print("PASS", label)


NODE = os.environ.get("MUSE2API_NODE") or shutil.which("node")


def run_js(cases: dict) -> dict:
    """在 node 里用极简 DOM 桩执行查看器脚本，返回 {case: 结果}。"""
    if not NODE:
        raise SystemExit("node required for JS assertions; install Node.js or set MUSE2API_NODE.")
    harness = r"""
const fs = require('fs');
const CASES = JSON.parse(require('fs').readFileSync(0, 'utf8'));
function mkEl(o){ o = o || {}; o.getAttribute = function(n){ return (o.attrs||{})[n] || null; };
  o.click = function(){ o.clicks = (o.clicks||0)+1; }; o.contains = function(x){ return (o.containsList||[]).indexOf(x)!==-1; };
  o.querySelector = function(){ return null; }; return o; }
const state = { imgs: [], videos: [], dialogs: [], clicks: {trigger:0, button:0} };
function dialogNode(text, videos, errorVideos){
  return { innerText: text||'', querySelectorAll: function(sel){ return sel==='video' ? (videos||[]) : []; },
           videos: videos||[], errors: errorVideos||0 };
}
function mkVideo(o){
  o = o || {};
  o.currentSrc = o.src || ''; o.src = o.currentSrc;
  o.closest = function(sel){
    if(sel.indexOf('[role=dialog]') !== -1) return o.dialog || null;
    if(sel.indexOf('[aria-hidden=true]') !== -1) return o.hidden ? dialogNode('') : null;
    if(sel.indexOf('hatch-chat-attachment-presentation') !== -1) return o.inCard ? dialogNode('') : null;
    return null;
  };
  if(o.error && o.dialog) o.dialog.errors = (o.dialog.errors||0)+1;
  return o;
}
globalThis.document = {
  querySelectorAll: function(sel){
    if(sel === 'video') return state.videos;
    if(sel === 'img') return state.imgs;
    if(sel.indexOf('video') !== -1) return state.dialogVideos || [];
    if(sel.indexOf('data-hatch-media-lightbox') !== -1 || sel.indexOf('[role=dialog]') !== -1) return state.dialogs;
    return [];
  },
};
function build(desc){
  state.imgs = []; state.videos = []; state.dialogs = []; state.dialogVideos = [];
  state.clicks = {trigger:0, button:0};
  const box = mkEl({containsList: []});
  if(desc.img !== undefined){
    const img = mkEl({currentSrc: desc.img, src: desc.img});
    const trigger = mkEl({}); trigger.clicks = 0;
    trigger.click = function(){ trigger.clicks++; state.clicks.trigger++; };
    box.querySelector = function(sel){ return sel === '[data-hatch-thread-media]' ? (desc.triggerNull ? null : trigger) : null; };
    const btn = mkEl({}); btn.clicks = 0;
    btn.click = function(){ btn.clicks++; state.clicks.button++; };
    box.containsList = [trigger, btn];
    img.closest = function(sel){
      if(sel.indexOf('hatch-chat-attachment-presentation') !== -1) return desc.noBox ? null : box;
      if(sel === 'button,[role=button]') return btn;
      return null;
    };
    img.getAttribute = function(){ return null; };
    state.imgs = [img];
  }
  (desc.videos || []).forEach(function(v){
    if(desc.dialogs) v.dialog = { innerText: '' };
    state.videos.push(mkVideo(v));
  });
  state.dialogs = (desc.dialogs || []).map(function(d){
    const vs = state.videos.filter(function(v){ return v.dialog; });
    if(d.error && vs.length) vs[0].error = { code: 4 };
    return dialogNode(d.text || '', vs);
  });
  return state;
}
const out = {};
for(const name of Object.keys(CASES)){
  build(CASES[name].dom || {});
  try { out[name] = eval(CASES[name].script); }
  catch(e){ out[name] = { error: String(e) }; }
  out[name + '__clicks'] = state.clicks;
}
console.log(JSON.stringify(out));
"""
    # 用例经 stdin 传给 node：不落临时文件（沙箱里 TEMP / data 的写入清理可能被拒绝）。
    raw = subprocess.check_output([NODE, "-e", harness],
                                  input=json.dumps(cases, ensure_ascii=False),
                                  text=True, encoding="utf-8")
    return json.loads(raw)


def js_script(template_name: str, *args) -> str:
    return module._js_call(getattr(ENGINE, template_name), *args)


# ---------- 1. 百分号不再参与格式化 ----------
poster = 'blob:poster-100%-#1"q\\x'
open_script = js_script("_OPEN_VIDEO_VIEWER_JS", poster)
ok(json.dumps(poster) in open_script and "100%" in open_script,
   "percent signs and quotes are inserted by _js_call, not Python %-formatting")
try:
    ENGINE._OPEN_VIDEO_VIEWER_JS % json.dumps(poster)
except TypeError as exc:            # 旧写法在这里就炸（Js 注释含 100% -> ValueError/TypeError）
    ok("ValueError" in type(exc).__name__ or "not all arguments converted" in str(exc),
       "the old %-format path rejects the same template (regression is real)")
else:
    raise AssertionError("old %-format path accepted the template; percent regression not covered")
# 模板里不能再有 %s 占位符，否则等于把风险留在原地
for name in ("_OPEN_VIDEO_VIEWER_JS", "_VIEWER_VIDEO_JS", "_OPEN_VIEWER_JS", "_VIEWER_IMG_JS"):
    ok("%s" not in getattr(ENGINE, name), "%s has no %s placeholder" % (name, "%s"))

# ---------- 2. 媒体触发器 / 头像 / 旧源 / 时长未知（真实执行 JS） ----------
video_script = js_script("_VIEWER_VIDEO_JS", ["blob:old"])
cases = {
    "trigger": {"script": js_script("_OPEN_VIDEO_VIEWER_JS", "blob:cover"),
                "dom": {"img": "blob:cover"}},
    "trigger_missing": {"script": js_script("_OPEN_VIDEO_VIEWER_JS", "blob:cover"),
                        "dom": {"img": "blob:cover", "triggerNull": True}},
    "trigger_no_poster": {"script": js_script("_OPEN_VIDEO_VIEWER_JS", "blob:missing"), "dom": {}},
    "stale_ignored": {"script": video_script,
                      "dom": {"videos": [{"src": "blob:old", "dialog": True, "readyState": 4,
                                          "videoWidth": 720, "videoHeight": 1280,
                                          "offsetWidth": 720, "offsetHeight": 1280,
                                          "duration": 6}]}},
    "duration_unknown": {"script": video_script,
                         "dom": {"videos": [{"src": "blob:new", "dialog": True, "readyState": 2,
                                             "videoWidth": 720, "videoHeight": 1280,
                                             "offsetWidth": 720, "offsetHeight": 1280,
                                             "duration": None}]}},
    "avatar_rejected": {"script": video_script,
                        "dom": {"videos": [{"src": "blob:avatar", "dialog": False, "readyState": 4,
                                            "videoWidth": 64, "videoHeight": 64,
                                            "offsetWidth": 64, "offsetHeight": 64, "duration": 3}]}},
    "aria_hidden_rejected": {"script": video_script,
                             "dom": {"videos": [{"src": "blob:hist", "dialog": True, "hidden": True,
                                                 "readyState": 4, "videoWidth": 720, "videoHeight": 1280,
                                                 "offsetWidth": 720, "offsetHeight": 1280, "duration": 3}]}},
    "card_video_rejected": {"script": video_script,
                            "dom": {"videos": [{"src": "blob:inline", "dialog": True, "inCard": True,
                                                "readyState": 4, "videoWidth": 720, "videoHeight": 1280,
                                                "offsetWidth": 720, "offsetHeight": 1280, "duration": 3}]}},
    "not_ready_rejected": {"script": video_script,
                           "dom": {"videos": [{"src": "blob:new", "dialog": True, "readyState": 0,
                                               "videoWidth": 0, "videoHeight": 0,
                                               "offsetWidth": 720, "offsetHeight": 1280, "duration": 0}]}},
    "state_closed": {"script": ENGINE._VIEWER_STATE_JS, "dom": {}},
    "state_open": {"script": ENGINE._VIEWER_STATE_JS, "dom": {"dialogs": [{"text": "视频"}]}},
    "state_error": {"script": ENGINE._VIEWER_STATE_JS,
                    "dom": {"dialogs": [{"text": "Video failed to load", "error": True}]}},
}
res = run_js(cases)
ok(res["trigger"] == "clicked" and res["trigger__clicks"]["trigger"] == 1,
   "opens the viewer by clicking [data-hatch-thread-media]")
ok(res["trigger_missing"] == "clicked" and res["trigger_missing__clicks"]["button"] == 1,
   "falls back to the poster button when no media trigger exists")
ok(res["trigger_no_poster"] == "no-poster", "a stale poster handle reports no-poster")
ok(res["stale_ignored"] == "null", "videos from a leftover viewer are ignored")
picked = json.loads(res["duration_unknown"])
ok(picked and picked["src"] == "blob:new" and picked["dur"] == 0 and picked["rs"] == 2,
   "an unknown duration (NaN) is kept and reported as dur=0")
ok(json.loads(res["avatar_rejected"]) is None, "an avatar video outside the lightbox is rejected")
ok(json.loads(res["aria_hidden_rejected"]) is None, "an aria-hidden history preview is rejected")
ok(json.loads(res["card_video_rejected"]) is None, "a video inside the chat attachment card is rejected")
ok(json.loads(res["not_ready_rejected"]) is None, "a video without metadata (readyState<2) waits")
ok(res["state_closed"] == "closed" and res["state_open"] == "open" and res["state_error"] == "error",
   "viewer state distinguishes closed / open / media-error")

# 百分号参数在真实执行里也不出错（stale 源里带 % 与引号）
pct_script = js_script("_VIEWER_VIDEO_JS", ['blob:a%b"c'])
pct = run_js({"pct": {"script": pct_script,
                      "dom": {"videos": [{"src": 'blob:a%b"c', "dialog": True, "readyState": 4,
                                          "videoWidth": 10, "videoHeight": 10,
                                          "offsetWidth": 10, "offsetHeight": 10, "duration": 1}]}}})
ok(pct["pct"] == "null", "percentage/quote characters in JS args stay data, not format specifiers")

# ---------- 3. 大原片延长等待：25s 后弹窗仍开则延长，但不越过任务剩余时间 ----------
def viewer_case(state_after_first: str, extend_unexpected: bool = False):
    clock = SimpleNamespace(now=0.0)
    fake_time = SimpleNamespace(time=lambda: clock.now,
                                sleep=lambda n: setattr(clock, "now", clock.now + n))
    page_calls = {"diag": 0}

    def js(script):
        if script == ENGINE._DIALOG_VIDEO_SRCS_JS:
            return "[]"
        if script == ENGINE._VIEWER_STATE_JS:
            return state_after_first
        if "var lbs=" in script:          # 诊断脚本
            page_calls["diag"] += 1
            return "{}"
        if script.startswith("(function(src)") or script.startswith("(function(stale)"):
            if clock.now < ENGINE._VIEWER_FIRST_WAIT + 5:
                return "null" if script.startswith("(function(stale)") else "clicked"
            if state_after_first == "open" or extend_unexpected:
                return json.dumps({"src": "blob:late", "w": 1280, "h": 720, "area": 921600,
                                   "dur": 10, "rs": 4})
        return "clicked"

    engine = ENGINE(SimpleNamespace(profile_dir=ROOT))
    engine.page = SimpleNamespace(js=js)
    engine._close_viewer = lambda: None      # 失败路径会调它；这里只量等待本身
    original_time = module.time
    module.time = fake_time
    try:
        best = engine._open_video_viewer("blob:cover")
        return best, clock.now
    finally:
        module.time = original_time


best, elapsed = viewer_case("open")
ok(best and best["src"] == "blob:late" and 30 <= elapsed <= ENGINE._VIEWER_MAX_WAIT,
   "a still-open viewer extends the wait once (%.1fs <= %.0fs)" % (elapsed, ENGINE._VIEWER_MAX_WAIT))
best_error, elapsed_error = viewer_case("error")
ok(best_error is None and elapsed_error <= ENGINE._VIEWER_FIRST_WAIT + 1,
   "a media error does not extend the wait (%.1fs)" % elapsed_error)
best_closed, elapsed_closed = viewer_case("closed")
ok(best_closed is None and elapsed_closed <= ENGINE._VIEWER_FIRST_WAIT + 1,
   "a closed viewer does not extend the wait (%.1fs)" % elapsed_closed)

# 任务剩余时间更短时必须听外层预算
clock = SimpleNamespace(now=0.0)
fake_time = SimpleNamespace(time=lambda: clock.now, sleep=lambda n: setattr(clock, "now", clock.now + n))
engine = ENGINE(SimpleNamespace(profile_dir=ROOT))
engine._close_viewer = lambda: None
engine.page = SimpleNamespace(js=lambda script: (
    "[]" if script == ENGINE._DIALOG_VIDEO_SRCS_JS else
    "open" if script == ENGINE._VIEWER_STATE_JS else
    "clicked" if script.startswith("(function(src)") else
    "null" if script.startswith("(function(stale)") else "{}"))
engine._local.viewer_deadline = clock.now + 30.0
original_time = module.time
module.time = fake_time
try:
    bounded = engine._open_video_viewer("blob:cover")
    bounded_elapsed = clock.now
    engine._local.viewer_deadline = clock.now + 3.2
    assert engine._open_video_viewer('blob:cover') is None
    ok(clock.now <= bounded_elapsed + 3.2, 'short budget also bounds the first wait')
finally:
    module.time = original_time
ok(bounded is None and bounded_elapsed <= 31,
   "the extended wait never overruns the task's remaining time (%.1fs <= 30s)" % bounded_elapsed)
ok(getattr(engine._local, "viewer_deadline", None) is None,
   "the task deadline is consumed, not reused by the next viewer")

print("VIEWER_REGRESSION %d passed" % checks)
