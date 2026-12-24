"""B1 compatibility surface with FaceFusion content analysis disabled.

The pinned FaceFusion runtime imports this module from workflows, previews,
streams, processor pre-checks, and benchmark cleanup.  Keep those public entry
points so upstream orchestration remains intact, but do not publish, download,
load, or execute the bundled NSFW classifiers.
"""

from functools import lru_cache
from typing import Tuple

from facefusion.types import DownloadScope, DownloadSet, Fps, InferencePool, ModelSet, VisionFrame


@lru_cache()
def create_static_model_set(_download_scope: DownloadScope) -> ModelSet:
	return {}


def get_inference_pool() -> InferencePool:
	return {}


def clear_inference_pool() -> None:
	return None


def collect_model_downloads() -> Tuple[DownloadSet, DownloadSet]:
	return {}, {}


def pre_check() -> bool:
	return True


def analyse_stream(_vision_frame: VisionFrame, _video_fps: Fps) -> bool:
	return False


def analyse_frame(_vision_frame: VisionFrame) -> bool:
	return False


@lru_cache()
def analyse_image(_image_path: str) -> bool:
	return False


@lru_cache()
def analyse_video(_video_path: str, _trim_frame_start: int, _trim_frame_end: int) -> bool:
	return False
