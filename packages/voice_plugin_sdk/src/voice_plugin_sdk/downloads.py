import os
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download
from huggingface_hub.utils import tqdm

ProgressCallback = Callable[[float], None]


def hf_snapshot_download(repo_id: str, local_dir: Path, on_progress: ProgressCallback) -> None:
    info = HfApi().model_info(repo_id, files_metadata=True)
    total = sum(s.size or 0 for s in info.siblings or []) or 1
    done = 0
    lock = threading.Lock()

    class ProgressBar(tqdm):
        def __init__(self, *args, **kwargs):
            self._counts_bytes = kwargs.get("unit") == "B"
            super().__init__(*args, **kwargs)

        def update(self, n=1):
            result = super().update(n)
            if self._counts_bytes:
                nonlocal done
                with lock:
                    done += n
                    on_progress(min(99.0, done * 100 / total))
            return result

    snapshot_download(repo_id, local_dir=local_dir, tqdm_class=ProgressBar)


def hf_remote_size(repo_id: str) -> int:
    info = HfApi().model_info(repo_id, files_metadata=True)
    return sum(s.size or 0 for s in info.siblings or [])


def dir_size(root: Path) -> int:
    total, stack = 0, [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def safe_remove(path: Path, root: Path) -> None:
    target, base = path.resolve(), root.resolve()
    if target == base or not target.is_relative_to(base):
        raise ValueError("path is outside the models directory")
    if target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        target.unlink()
