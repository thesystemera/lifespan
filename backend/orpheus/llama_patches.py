import os
import sys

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

if os.name == "nt" and os.path.isdir(_torch_lib):
    os.environ["PATH"] = os.pathsep.join(_dll_dirs + [os.environ.get("PATH", "")])
    for _dll_dir in _dll_dirs:
        os.add_dll_directory(_dll_dir)

import onnxruntime as _onnxruntime

if os.name == "nt":
    _onnxruntime.preload_dlls(cuda=True, cudnn=True, msvc=True, directory="")

import llama_cpp as _llama_cpp
from core.config import get_settings
from services import logger
_settings = get_settings()

if not _llama_cpp.llama_supports_gpu_offload():
    raise RuntimeError(
        "llama-cpp-python was installed WITHOUT CUDA support. "
        "Rebuild the Docker image with --no-binary llama-cpp-python to force GPU compilation."
    )

logger.server("  [bootstrap] llama-cpp-python GPU support: CONFIRMED")

_orig_llama_init = _llama_cpp.Llama.__init__

def _patched_llama_init(self, *args, **kwargs):
    kwargs.setdefault("flash_attn", True)
    kwargs.setdefault("n_gpu_layers", -1)
    if kwargs.get("n_ctx") == 0:
        kwargs["n_ctx"] = _settings.TTS_N_CTX
    kwargs.setdefault("n_batch", _settings.TTS_N_BATCH)
    kwargs.setdefault("n_ubatch", _settings.TTS_N_UBATCH)
    model_path = kwargs.get("model_path", "?")
    n_gpu = kwargs.get("n_gpu_layers", -1)
    logger.server(
        "  [bootstrap] Loading model: %s | n_ctx=%s n_batch=%s n_gpu_layers=%s",
        model_path, kwargs.get("n_ctx"), kwargs.get("n_batch"), n_gpu,
    )
    return _orig_llama_init(self, *args, **kwargs)

_llama_cpp.Llama.__init__ = _patched_llama_init

_orig_llama_call = _llama_cpp.Llama.__call__

def _patched_llama_call(self, *args, **kwargs):
    kwargs.setdefault("repeat_penalty", _settings.TTS_REPEAT_PENALTY)
    if _settings.TTS_FREQUENCY_PENALTY != 0.0:
        kwargs.setdefault("frequency_penalty", _settings.TTS_FREQUENCY_PENALTY)
    return _orig_llama_call(self, *args, **kwargs)

_llama_cpp.Llama.__call__ = _patched_llama_call
