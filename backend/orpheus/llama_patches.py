import os
import sys

from core.config import get_settings
from services import logger

_settings = get_settings()

os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
_tts_gpu = _settings.TTS_CUDA_VISIBLE_DEVICES or os.environ.get("CUDA_VISIBLE_DEVICES", "")
if _tts_gpu:
    os.environ["CUDA_VISIBLE_DEVICES"] = _tts_gpu
os.environ.setdefault("GGML_CUDA_FORCE_MMQ", "1")

_torch_lib = os.path.abspath(
    os.path.join(os.path.dirname(sys.executable), "..", "Lib", "site-packages", "torch", "lib")
)
_site_packages = os.path.abspath(
    os.path.join(os.path.dirname(sys.executable), "..", "Lib", "site-packages")
)
_nvidia_root = os.path.join(_site_packages, "nvidia")

_dll_dirs = []
if os.name == "nt" and os.path.isdir(_nvidia_root):
    for _name in os.listdir(_nvidia_root):
        _bin_dir = os.path.join(_nvidia_root, _name, "bin")
        if os.path.isdir(_bin_dir):
            _dll_dirs.append(_bin_dir)
if os.name == "nt" and os.path.isdir(_torch_lib):
    _dll_dirs.append(_torch_lib)

if os.name == "nt" and _dll_dirs:
    os.environ["PATH"] = os.pathsep.join(_dll_dirs + [os.environ.get("PATH", "")])
    for _dll_dir in _dll_dirs:
        os.add_dll_directory(_dll_dir)

import onnxruntime as _onnxruntime

if os.name == "nt":
    _onnxruntime.preload_dlls(cuda=True, cudnn=True, msvc=True, directory="")

import llama_cpp as _llama_cpp

if not _llama_cpp.llama_supports_gpu_offload():
    raise RuntimeError(
        "llama-cpp-python was installed WITHOUT CUDA support. Rebuild it with "
        "CMAKE_ARGS='-DGGML_CUDA=on -DCMAKE_CUDA_ARCHITECTURES=61;75' and --no-binary llama-cpp-python "
        "(see start_tts_server.bat)."
    )

logger.server("  [bootstrap] llama-cpp-python GPU support: CONFIRMED | CUDA_VISIBLE_DEVICES=%s (%s order)",
              os.environ.get("CUDA_VISIBLE_DEVICES", "<all>"), os.environ.get("CUDA_DEVICE_ORDER"))

_orig_llama_init = _llama_cpp.Llama.__init__

def _patched_llama_init(self, *args, **kwargs):
    kwargs.setdefault("flash_attn", _settings.TTS_FLASH_ATTN)
    kwargs.setdefault("n_gpu_layers", -1)
    if kwargs.get("n_ctx") == 0:
        kwargs["n_ctx"] = _settings.TTS_N_CTX
    kwargs.setdefault("n_batch", _settings.TTS_N_BATCH)
    kwargs.setdefault("n_ubatch", _settings.TTS_N_UBATCH)
    model_path = kwargs.get("model_path", "?")
    n_gpu = kwargs.get("n_gpu_layers", -1)
    logger.server(
        "  [bootstrap] Loading model: %s | n_ctx=%s n_batch=%s n_gpu_layers=%s flash_attn=%s",
        model_path, kwargs.get("n_ctx"), kwargs.get("n_batch"), n_gpu, kwargs.get("flash_attn"),
    )
    return _orig_llama_init(self, *args, **kwargs)

_llama_cpp.Llama.__init__ = _patched_llama_init
