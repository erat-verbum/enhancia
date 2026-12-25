"""Built-in worker option schemas and stage validation."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

UNSET = object()


@dataclass(frozen=True)
class OptionSpec:
    key: str
    label: str
    type: str  # enum | string | integer | boolean | string_list | integer_list
    default: Any = UNSET
    required: bool = False
    choices: tuple[Any, ...] = ()
    minimum: int | None = None
    description: str = ""

    def to_public(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "required": self.required,
            "has_default": self.default is not UNSET,
            "description": self.description,
        }
        if self.default is not UNSET:
            out["default"] = self.default
        if self.choices:
            out["choices"] = list(self.choices)
        if self.minimum is not None:
            out["minimum"] = self.minimum
        return out


@dataclass(frozen=True)
class WorkerSpec:
    id: str
    label: str
    default_url: str
    default_window_restricted: bool
    options: tuple[OptionSpec, ...] = field(default_factory=tuple)

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "default_url": self.default_url,
            "default_window_restricted": self.default_window_restricted,
            # no_mux is accepted as false for compatibility but cannot produce the MKV stages need.
            "options": [spec.to_public() for spec in self.options if spec.key != "no_mux"],
        }


GRAIN_PRESETS = (
    "Classic35",
    "Classic35-1",
    "Classic35-2",
    "Classic35-3",
    "Modern35",
    "Modern35-1",
    "Modern35-2",
    "Modern35-3",
    "16mm",
    "16mm-1",
    "16mm-2",
    "16mm-3",
    "Super8",
    "MaxMid",
    "None",
)


def _grain_option() -> OptionSpec:
    return OptionSpec(
        "grain_preset",
        "Grain preset",
        "enum",
        default="Classic35",
        choices=GRAIN_PRESETS,
        description="Bundled AV1 film grain preset (case-insensitive); choose None to disable grain.",
    )


WORKER_SPECS: dict[str, WorkerSpec] = {
    spec.id: spec
    for spec in (
        WorkerSpec(
            id="realviformer",
            label="RealViformer",
            default_url="http://realviformer:8080",
            default_window_restricted=True,
            options=(
                OptionSpec("mode", "Mode", "enum", default="4x-3x", choices=("4x", "4x-2x", "4x-3x")),
                _grain_option(),
                OptionSpec(
                    "input_pixels",
                    "Input pixels",
                    "enum",
                    default="native",
                    choices=("native", "square"),
                ),
            ),
        ),
        WorkerSpec(
            id="flashvsrplus",
            label="FlashVSR+",
            default_url="http://flashvsrplus:8080",
            default_window_restricted=True,
            options=(
                OptionSpec(
                    "mode",
                    "Mode",
                    "enum",
                    required=True,
                    choices=("2x", "4x", "4x-2x", "4x-3x"),
                ),
                _grain_option(),
                OptionSpec(
                    "input_pixels",
                    "Input pixels",
                    "enum",
                    default="native",
                    choices=("native",),
                    description="Only native storage pixels are supported by this worker.",
                ),
            ),
        ),
        WorkerSpec(
            id="subtitleconverter",
            label="Subtitle converter",
            default_url="http://subtitleconverter:8080",
            default_window_restricted=False,
            options=(
                OptionSpec("langs", "Languages", "string_list", description="Three-letter codes; empty means all eligible."),
                OptionSpec("tracks", "Track IDs", "integer_list", minimum=1, description="Subtitle track IDs; empty means all eligible."),
                OptionSpec("all_languages", "All languages", "boolean", default=False),
                OptionSpec("keep_non_western", "Keep non-Western", "boolean", default=False),
                OptionSpec("save_srts", "Save SRTs", "boolean", default=False),
                OptionSpec("no_mux", "No mux", "boolean", default=False, description="Not allowed in a pipeline stage."),
                OptionSpec("no_nocr_italics", "Disable nOCR italics", "boolean", default=False),
                OptionSpec("no_consensus", "Disable consensus repair", "boolean", default=False),
                OptionSpec("workers", "Workers", "integer", default=8, minimum=1),
            ),
        ),
    )
}

WORKER_IDS = tuple(WORKER_SPECS)


def default_worker_urls() -> dict[str, str]:
    return {spec.id: spec.default_url for spec in WORKER_SPECS.values()}


def validate_options(worker: str, options: Any) -> dict[str, Any]:
    """Validate and normalize stage options, applying documented defaults."""
    spec = WORKER_SPECS.get(worker)
    if spec is None:
        raise ValueError(f"unknown worker type: {worker}")
    if not isinstance(options, dict):
        raise ValueError("options must be an object")

    known = {option.key for option in spec.options}
    unknown = set(options) - known
    if unknown:
        raise ValueError(f"unknown option(s) for {worker}: {', '.join(sorted(unknown))}")

    normalized: dict[str, Any] = {}
    for option in spec.options:
        present = option.key in options
        if not present:
            if option.default is not UNSET:
                normalized[option.key] = option.default
            elif option.required:
                raise ValueError(f"option '{option.key}' is required for {worker}")
            continue

        value = options[option.key]
        if option.key == "grain_preset":
            if value is None:
                value = "None"
            elif isinstance(value, str):
                raw = value.strip()
                if raw.lower() in ("none", "off", ""):
                    value = "None"
                else:
                    match = next(
                        (choice for choice in option.choices if choice.lower() == raw.lower()),
                        None,
                    )
                    if match is not None:
                        value = match
        if option.type == "enum":
            if value not in option.choices:
                raise ValueError(
                    f"option '{option.key}' must be one of: {', '.join(map(str, option.choices))}"
                )
            normalized[option.key] = value
        elif option.type == "string":
            if not isinstance(value, str) or not value:
                raise ValueError(f"option '{option.key}' must be a non-empty string")
            normalized[option.key] = value
        elif option.type == "integer":
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"option '{option.key}' must be an integer")
            if option.minimum is not None and value < option.minimum:
                raise ValueError(f"option '{option.key}' must be at least {option.minimum}")
            normalized[option.key] = value
        elif option.type == "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"option '{option.key}' must be a boolean")
            normalized[option.key] = value
        elif option.type == "string_list":
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item for item in value
            ):
                raise ValueError(f"option '{option.key}' must be a list of non-empty strings")
            if not value and option.default is UNSET:
                continue
            normalized[option.key] = list(value)
        elif option.type == "integer_list":
            if not isinstance(value, list) or any(
                not isinstance(item, int) or isinstance(item, bool) for item in value
            ):
                raise ValueError(f"option '{option.key}' must be a list of integers")
            if option.minimum is not None and any(item < option.minimum for item in value):
                raise ValueError(f"option '{option.key}' values must be at least {option.minimum}")
            if not value and option.default is UNSET:
                continue
            normalized[option.key] = list(value)
        else:  # pragma: no cover - schema definition error
            raise RuntimeError(f"unsupported option type: {option.type}")

    if worker == "subtitleconverter" and normalized.get("no_mux") is True:
        raise ValueError("no_mux is not supported in pipeline stages because they must produce an MKV")
    return normalized


def validate_stage(stage: Any) -> dict[str, Any]:
    if not isinstance(stage, dict):
        raise ValueError("stage must be an object")
    worker = stage.get("worker")
    if not isinstance(worker, str) or worker not in WORKER_SPECS:
        raise ValueError(f"unknown worker type: {worker}")
    options = validate_options(worker, stage.get("options", {}))
    window_restricted = stage.get(
        "window_restricted", WORKER_SPECS[worker].default_window_restricted
    )
    if not isinstance(window_restricted, bool):
        raise ValueError("window_restricted must be a boolean")
    return {
        "worker": worker,
        "options": options,
        "window_restricted": window_restricted,
    }


def validate_stages(stages: Any) -> list[dict[str, Any]]:
    if not isinstance(stages, list) or not stages:
        raise ValueError("a pipeline needs at least one stage")
    return [validate_stage(stage) for stage in stages]
