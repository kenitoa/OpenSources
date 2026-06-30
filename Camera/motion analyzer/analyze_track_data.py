import importlib.util
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[2] / "analyzer" / "motion_analysis.py"
WRAPPER_MODE = "compatibility_delegate"
ROOT_ANALYZER_PATH = MODULE_PATH


def load_module():
    spec = importlib.util.spec_from_file_location("root_motion_analysis", MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load root motion analyzer: {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_module = load_module()
MotionProfileRecommendations = _module.MotionProfileRecommendations
TRACK_SCHEMA = _module.TRACK_SCHEMA
DEFAULT_ROOT = _module.DEFAULT_ROOT
DEFAULT_TRACK_DATA_DIR = _module.DEFAULT_TRACK_DATA_DIR
DEFAULT_PROFILE_PATH = _module.DEFAULT_PROFILE_PATH
iter_track_vectors = _module.iter_track_vectors
clamp = _module.clamp
percentile = _module.percentile
summary = _module.summary
rate = _module.rate
build_profile = _module.build_profile
default_recommendations = _module.default_recommendations
count_non_v3_records = _module.count_non_v3_records
analyze_track_data = _module.analyze_track_data
main = _module.main
DELEGATED_SYMBOLS = (
    "iter_track_vectors",
    "build_profile",
    "analyze_track_data",
    "main",
)


if __name__ == "__main__":
    main()
