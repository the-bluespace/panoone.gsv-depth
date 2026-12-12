"""Controller-side post-processing for acquired Street View depth payloads."""

import asyncio
import json
import sys
import time
from pathlib import Path
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[2]
if Path(__file__).with_name("panoone_sdk").is_dir():
    REPOSITORY = next(root for root in Path(sys.executable).resolve().parents if (root / "mapillary-runtime" / "depth_maps.py").is_file())
sys.path[:0] = [str(REPOSITORY / "sdk" / "python" / "src"), str(REPOSITORY / "mapillary-runtime")]

from depth_maps import decode_depth  # noqa: E402
from panoone_sdk import PluginError, run_plugin  # noqa: E402
from PIL import Image  # noqa: E402


def _publish(path, write):
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.part")
    try:
        write(temporary)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _checks_existing_preview(path):
    try:
        with Image.open(path) as image:
            image.verify()
            return image.format == "PNG"
    except (OSError, ValueError, SyntaxError):
        return False


def _process(files, params):
    if not params and not files:
        return {"files": []}
    root = Path(params["outputDir"]).resolve(strict=True)
    filename = params["outputFilename"]
    image = (root / filename).resolve()
    if image == root or not image.is_relative_to(root):
        raise PluginError("invalid_data", "Depth output path is outside the acquisition folder")
    raw = [Path(path).resolve(strict=True) for path in files if str(path).endswith(".depth.raw")]
    if len(raw) > 1 or any(not path.is_relative_to(root) for path in raw):
        raise PluginError("invalid_data", "Invalid depth input")

    settings = params.get("settings") or {}
    save_image = settings.get("saveDepthMaps", True)
    save_metadata = settings.get("saveDepthMapMetadata", save_image)
    if not save_image and not save_metadata:
        return {"files": [], "metadata": {"depthMapStatus": "disabled"}}

    image.parent.mkdir(parents=True, exist_ok=True)
    preview = image.with_name(f"{image.stem}.depthmap.png")
    sidecar = image.with_name(f"{image.stem}.depthmap.json")
    output_files = []
    metadata = {"depthMapStatus": "missing", "depthMapPath": "", "depthMapError": ""}
    details = {}
    if raw:
        try:
            request = {"payload": raw[0].read_text(encoding="utf-8")}
            reuse = save_image and not settings.get("overwrite") and _checks_existing_preview(preview)
            if save_image and not reuse:
                def decode_preview(temporary):
                    details.update(decode_depth({**request, "outputPath": str(temporary)}))

                _publish(preview, decode_preview)
            else:
                details.update(decode_depth(request))
            if reuse:
                try:
                    details["previewEncoding"] = json.loads(sidecar.read_text(encoding="utf-8")).get(
                        "previewEncoding", "existing-preview-encoding-unspecified"
                    )
                except (OSError, ValueError):
                    details["previewEncoding"] = "existing-preview-encoding-unspecified"
            metadata.update(depthMapStatus="saved" if save_image else "disabled",
                            depthMapWidth=details.pop("width"), depthMapHeight=details.pop("height"))
            if save_image:
                metadata["depthMapPath"] = preview.relative_to(root).as_posix()
                output_files.append(str(preview))
        except Exception as error:
            # The 0.6.6 text, kept for manifest and sidecar parity.
            metadata.update(depthMapStatus="error",
                            depthMapError=f"Google 深度解码失败（exit code: 1）：PanoOn Python exception: {error}")
    else:
        metadata["depthMapError"] = "Street View metadata did not include a depth map."

    if save_metadata:
        value = {
            "schemaVersion": 1,
            "status": "available" if details and metadata["depthMapStatus"] == "disabled" else metadata["depthMapStatus"],
            "panoid": params["recordId"],
            "imagePath": filename,
            "depthMapPath": metadata["depthMapPath"],
            "depthMapWidth": metadata.get("depthMapWidth"),
            "depthMapHeight": metadata.get("depthMapHeight"),
            "generatedAtMillis": time.time_ns() // 1_000_000,
            "error": metadata["depthMapError"],
            **details,
        }
        _publish(sidecar, lambda path: path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8"))
        output_files.append(str(sidecar))
    return {"files": output_files, "metadata": metadata}


async def postprocess(params, _ctx):
    if params["postprocessor"] != "decode":
        raise PluginError("invalid_data", "Unknown depth post-processor", code="unknown_postprocessor")
    return await asyncio.to_thread(_process, params["files"], params["params"])


if __name__ == "__main__":
    sys.exit(run_plugin(methods={"postprocess.run": postprocess}))
