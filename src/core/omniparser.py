from __future__ import annotations

import base64
import io
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List

from PIL import Image

_OMNIPARSER_LOCK = threading.Lock()
_OMNIPARSER_INSTANCE = None
_OMNIPARSER_CONFIG: Dict[str, Any] | None = None


@dataclass(frozen=True)
class OmniParserResult:
    annotated_image: Image.Image
    elements: List[Dict[str, Any]]


def _default_repo_root() -> Path:
    return Path(__file__).resolve().parents[1] / "third_party" / "OmniParser"


def _build_config(overrides: Dict[str, Any] | None = None) -> Dict[str, Any]:
    repo_root = _default_repo_root()
    default_config = {
        "som_model_path": os.environ.get(
            "OMNIPARSER_SOM_MODEL_PATH",
            str(repo_root / "weights" / "icon_detect" / "model.pt"),
        ),
        "caption_model_name": os.environ.get(
            "OMNIPARSER_CAPTION_MODEL_NAME",
            "florence2",
        ),
        "caption_model_path": os.environ.get(
            "OMNIPARSER_CAPTION_MODEL_PATH",
            str(repo_root / "weights" / "icon_caption_florence"),
        ),
        "BOX_TRESHOLD": float(os.environ.get("OMNIPARSER_BOX_THRESHOLD", "0.05")),
    }
    if overrides:
        default_config.update(overrides)
    return default_config


def _ensure_repo_available(repo_root: Path) -> None:
    if not repo_root.exists():
        raise FileNotFoundError(
            f"OmniParser repo not found at {repo_root}. Clone it from GitHub first."
        )


def _validate_weights(config: Dict[str, Any]) -> None:
    missing = []
    for key in ("som_model_path", "caption_model_path"):
        path = Path(str(config[key]))
        if not path.exists():
            missing.append(str(path))
    if missing:
        raise FileNotFoundError(
            "OmniParser weights not found. Download the OmniParser weights and "
            f"place them at: {', '.join(missing)}"
        )


def _encode_image(image: Image.Image) -> str:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _decode_image(encoded: str) -> Image.Image:
    data = base64.b64decode(encoded)
    return Image.open(io.BytesIO(data))


def _get_omniparser(config: Dict[str, Any]):
    global _OMNIPARSER_INSTANCE, _OMNIPARSER_CONFIG

    repo_root = _default_repo_root()
    _ensure_repo_available(repo_root)
    _validate_weights(config)

    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    from util.omniparser import Omniparser  # type: ignore

    if _OMNIPARSER_INSTANCE is None or _OMNIPARSER_CONFIG != config:
        _OMNIPARSER_INSTANCE = Omniparser(config)
        _OMNIPARSER_CONFIG = dict(config)
    return _OMNIPARSER_INSTANCE


def parse_with_omniparser(
    image: Image.Image, config_overrides: Dict[str, Any] | None = None
) -> OmniParserResult:
    config = _build_config(config_overrides)
    with _OMNIPARSER_LOCK:
        omniparser = _get_omniparser(config)
    encoded = _encode_image(image)
    labeled_base64, parsed_content_list = omniparser.parse(encoded)
    labeled_image = _decode_image(labeled_base64)
    return OmniParserResult(
        annotated_image=labeled_image,
        elements=list(parsed_content_list),
    )
