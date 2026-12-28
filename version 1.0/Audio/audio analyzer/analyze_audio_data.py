import importlib.util
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[2] / "analyzer" / "audio_analysis.py"
WRAPPER_MODE = "compatibility_delegate"
ROOT_ANALYZER_PATH = MODULE_PATH


def load_module():
    spec = importlib.util.spec_from_file_location("root_audio_analysis", MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load root audio analyzer: {MODULE_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_module = load_module()
AudioProfileRecommendations = _module.AudioProfileRecommendations
KNOWN_AUDIO_SCHEMAS = _module.KNOWN_AUDIO_SCHEMAS
DEFAULT_ROOT = _module.DEFAULT_ROOT
DEFAULT_AUDIO_DATA_DIR = _module.DEFAULT_AUDIO_DATA_DIR
DEFAULT_PROFILE_PATH = _module.DEFAULT_PROFILE_PATH
iter_audio_vectors = _module.iter_audio_vectors
normalize_audio_schema = _module.normalize_audio_schema
clamp = _module.clamp
percentile = _module.percentile
summarize = _module.summarize
build_profile = _module.build_profile
write_profile = _module.write_profile
analyze_audio_data = _module.analyze_audio_data
main = _module.main
DELEGATED_SYMBOLS = (
    "iter_audio_vectors",
    "build_profile",
    "analyze_audio_data",
    "main",
)


if __name__ == "__main__":
    main()
