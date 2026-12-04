import functools

import torch

from services import logger

def _has_kernels_for(major: int, minor: int) -> bool:
    for arch in torch.cuda.get_arch_list():
        kind, _, num = arch.partition("_")
        if not num.isdigit():
            continue
        arch_major, arch_minor = divmod(int(num), 10)
        if kind == "sm" and arch_major == major and arch_minor <= minor:
            return True
        if kind == "compute" and (arch_major, arch_minor) <= (major, minor):
            return True
    return False

@functools.lru_cache(maxsize=1)
def torch_device() -> str:
    if not torch.cuda.is_available():
        logger.warning("CUDA unavailable - torch models run on CPU")
        return "cpu"
    major, minor = torch.cuda.get_device_capability()
    if not _has_kernels_for(major, minor):
        logger.warning("Torch build has no kernels for sm_%d%d (%s) - torch models run on CPU", major, minor, torch.cuda.get_arch_list())
        return "cpu"
    return "cuda"
