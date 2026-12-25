"""PyInstaller 启动钩子：在冻结环境里直接加载 OpenCV 原生扩展。

背景
----
OpenCV 的 `cv2/__init__.py` 里有一个自举加载器：它先把扩展目录插到
`sys.path` 前端，再执行 `importlib.import_module("cv2")`，期望这次解析到
同目录下的 `cv2.abi3.so`。

但 PyInstaller 会把 `cv2` 作为**包**注册进 PYZ。于是这一次 `import cv2`
仍然解析回同一个包，包的 bootstrap 于是再次被调用，触发它自己的递归保护：

    ImportError: ERROR: recursion is detected during loading of "cv2"
                 binary extensions. Check OpenCV installation.

结果就是打包版里 cv2 完全不可用（视频解码、指纹全部失效），而且因为
`core` 里都是 `try: import cv2 / except: 降级`，故障是静默的。

做法
----
启动时用 `spec_from_file_location` 直接加载 `cv2.abi3.so`，并把结果注册为
顶层模块 `cv2`。这样后续任何 `import cv2` 都直接命中原生模块，不再经过包的
自举逻辑。本项目只用到 cv2 的算法/编解码接口，不依赖 `cv2.data` 等包级资源。
"""

import importlib.util
import os
import sys


def _install_native_cv2():
    if not getattr(sys, "frozen", False) or "cv2" in sys.modules:
        return
    base = getattr(sys, "_MEIPASS", "") or os.path.dirname(sys.executable)
    candidates = [
        os.path.join(base, "cv2", "cv2.abi3.so"),
        os.path.join(base, "cv2", "cv2.so"),
        os.path.join(base, "cv2.abi3.so"),
    ]
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            spec = importlib.util.spec_from_file_location("cv2", path)
            module = importlib.util.module_from_spec(spec)
            sys.modules["cv2"] = module
            spec.loader.exec_module(module)
            return
        except Exception as e:  # 失败则保持未注册，交由上层降级
            sys.modules.pop("cv2", None)
            print(f"[cv2-hook] 原生扩展加载失败：{path}（{e}）", file=sys.stderr)


_install_native_cv2()
