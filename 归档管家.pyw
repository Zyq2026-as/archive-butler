import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 诊断开关：不打开界面，直接跑一遍“检查更新→校验→替换→启动新版本”的完整链路。
# 结果写进 更新\_selftest.log，供发版前回归用。正常双击启动不会走这里。
if len(sys.argv) > 1 and sys.argv[1] == "--selftest-update":
    from core import settings, updater

    def _log(msg):
        try:
            p = settings.APP_DIR / "更新" / "_selftest.log"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(msg, encoding="utf-8")
        except Exception:
            pass

    cfg = settings.load()
    cand = updater.find_candidate(cfg)
    if not cand:
        _log("NO_CANDIDATE")
        sys.exit(2)
    ok, info = updater.verify_package(cand["path"], cand.get("sha256"), cand.get("size"))
    lines = [
        f"候选: v{updater.ver_text(cand['version'])}  {cand['path'].name}",
        f"来源清单: {cand.get('from_manifest')}",
        f"校验: {ok}  {info.get('msg', '')}",
        f"sha256: {info.get('sha256', '')}",
        f"签名: {info.get('sign_status', '')} {info.get('signer', '')}",
    ]
    if not ok:
        _log("\n".join(lines))
        sys.exit(3)
    r = updater.apply_update(cfg, cand["path"], updater.ver_text(cand["version"]),
                             cand.get("sha256"), cand.get("size"))
    lines.append(f"发起替换: {r['ok']}  {r.get('msg', '')}")
    lines.append(f"备份: {r.get('backup', '')}")
    _log("\n".join(lines))
    sys.exit(0 if r["ok"] else 4)

from ui import main

if __name__ == "__main__":
    main()
