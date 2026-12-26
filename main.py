#!/usr/bin/env python3
"""本地媒体查重 GUI 工具 —— 程序入口。

纯本地运行，不上传任何文件；图片按 MD5 精准查重，视频按 MD5 + OCR 双方案查重。

启动：
    cd media_dedup
    python main.py
"""

import sys
import os

# 确保能以「python main.py」直接运行时正确导入 core / ui 包
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def _selftest():
    """无界面自检：Python / OpenCV / numpy / OCR 后端，可选跑一次真实解码。

    通过环境变量 MEDIADEDUP_SELFTEST=1 触发，正常启动流程不受影响。
    可选 MEDIADEDUP_SELFTEST_VIDEO=/path/to/x.mp4 额外验证段级指纹抽取。
    """
    print(f"PYTHON={sys.version.split()[0]}")
    print(f"PRE_OPENCV_FLAG={hasattr(sys, 'OpenCV_LOADER')} "
          f"FROZEN={getattr(sys, 'frozen', False)}")
    # OpenCV 的加载器用 sys.OpenCV_LOADER 做递归保护：若此前有一次失败的加载，
    # 后续 import 只会报"recursion"，真实原因被掩盖。这里清掉标志以复现首错。
    if hasattr(sys, "OpenCV_LOADER"):
        del sys.OpenCV_LOADER
    try:
        import cv2
        import numpy
        print(f"CV2={cv2.__version__} NUMPY={numpy.__version__}")
    except Exception as e:
        import traceback
        print(f"CV2_ERROR={type(e).__name__}: {e}")
        traceback.print_exc()

    video = os.environ.get("MEDIADEDUP_SELFTEST_VIDEO")
    if video:
        try:
            from core import videopipe
            print(f"DECODE={videopipe.describe()}")
            from core.video_segment import extract_signature
            sig = extract_signature(video, want_probes=True)
            print(f"SIG_POINTS={sig.n} STEP={sig.step:.2f} "
                  f"DUR={sig.duration:.1f} ENGINE={sig.engine} "
                  f"PROBES={len(sig.probes)} NOTE={sig.note or '-'}")
        except Exception as e:
            print(f"SIG_ERROR={type(e).__name__}: {e}")

    from core.video_ocr import OCREngine
    logs = []
    engine = OCREngine(on_log=lambda m, lvl="info": logs.append((lvl, m)))
    ok = engine.available
    for lvl, msg in logs:
        print(f"[{lvl}] {msg}")
    print(f"OCR_AVAILABLE={ok}")
    print(f"OCR_BACKEND={engine._backend}")

    # ---- 索引 / 缓存可用性（冻结环境里 sqlite3、numpy、目录权限任一缺失都会失效）----
    try:
        from core import indexdb, sigcache
        probe = "__selftest__"
        indexdb.connect()
        indexdb.save_state({probe: [1, 2, 3]}, [])
        got, _m, _thr = indexdb.load_state(probe)
        indexdb.forget_keys([probe])
        # 阈值感知缓存：写入的最低阈值须能读回，否则调低阈值重算会失效
        indexdb.save_state({probe: [1, 2, 3]}, [], 0.5)
        _g2, _m2, thr = indexdb.load_state(probe)
        indexdb.forget_keys([probe])
        st = indexdb.stats()
        print(f"INDEX_DB={st['path']}")
        print(f"INDEX_RW={'OK' if len(got) == 3 else 'FAIL'}")
        print(f"INDEX_THRESHOLD={'OK' if abs(thr - 0.5) < 1e-9 else 'FAIL'}")
        print(f"INDEX_FILES={st['files']} PAIRS={st['pairs']}")
        print(f"SIGCACHE_DIR={sigcache.cache_dir()}")
    except Exception as e:
        print(f"INDEX_ERROR={type(e).__name__}: {e}")

    sys.exit(0 if ok else 2)


def main():
    if os.environ.get("MEDIADEDUP_SELFTEST") == "1":
        _selftest()
        return
    try:
        from PyQt5.QtCore import Qt
        from PyQt5.QtWidgets import QApplication
    except ImportError:
        print("缺少依赖 PyQt5，请先安装：")
        print("  pip install -r requirements.txt")
        sys.exit(1)

    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)

    from ui.main_window import MainWindow
    from ui.theme import apply_darkroom_theme

    app = QApplication(sys.argv)
    app.setApplicationName("MediaDedup")
    app.setApplicationDisplayName("MediaDedup")
    apply_darkroom_theme(app)
    window = MainWindow()
    window.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
