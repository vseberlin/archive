"""Read a new photo from stdin and produce local research clues as JSON."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile

from PIL import Image, ImageOps

from .imaging import display_rgb
from .workbench_dinov3_batch import MODEL, _VECTOR_CONTRACT, _WEIGHTS


MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 32_000_000
FORMATS = ("JPEG", "PNG")


def decode_photo(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Photo exceeds 16 MiB")
    with Image.open(io.BytesIO(raw), formats=FORMATS) as image:
        if (image.format not in FORMATS or image.width * image.height > MAX_PIXELS
                or getattr(image, "n_frames", 1) != 1):
            raise ValueError("Expected one photo of at most 32 megapixels")
        image.verify()
    with Image.open(io.BytesIO(raw), formats=FORMATS) as image:
        with ImageOps.exif_transpose(image) as oriented:
            if 'A' in oriented.getbands() or 'transparency' in oriented.info:
                # Match the white browser preview, including palette transparency.
                with oriented.convert('RGBA') as layer:
                    rgb = Image.new('RGB', layer.size, 'white')
                    rgb.paste(layer, mask=layer.getchannel('A'))
            else:
                rgb, _ = display_rgb(oriented)
    rgb.info.clear()
    return rgb


def read_ocr(image):
    with image.copy() as resized, io.BytesIO() as png:
        resized.thumbnail((3000, 3000), Image.Resampling.LANCZOS)
        resized.save(png, "PNG")
        result = subprocess.run(
            ["/usr/bin/tesseract", "stdin", "stdout", "-l", "deu", "--psm", "11"],
            input=png.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=20,
        )
    return result.stdout.decode("utf-8").strip() or None


def encode_images(images, runner):
    with ZipFile(runner) as archive:
        weights = archive.getinfo("model.safetensors")
        if weights.file_size > 100 * 1024 * 1024:
            raise ValueError("DINOv3 weights exceed size limit")
        raw = archive.read(weights)
    if hashlib.sha256(raw).hexdigest() != _WEIGHTS:
        raise ValueError("Unexpected DINOv3 weight file")

    import timm
    import torch
    from safetensors.torch import load
    from torchvision import transforms

    torch.set_num_threads(1)
    torch.backends.mkldnn.enabled = False
    contract = _VECTOR_CONTRACT
    size = tuple(contract["letterbox"])
    model = timm.create_model(MODEL, pretrained=False, num_classes=0,
                              global_pool="token", img_size=size)
    model.load_state_dict(load(raw), strict=True)
    del raw
    model.eval()
    normalization = contract["normalization"]
    padding = tuple(round(value * 255) for value in normalization["mean"])
    transform = transforms.Compose([transforms.ToTensor(), transforms.Normalize(**normalization)])
    tensors = []
    for image in images:
        with ImageOps.pad(image, size, method=Image.Resampling.BICUBIC, color=padding) as framed:
            tensors.append(transform(framed))
    with torch.inference_mode():
        vectors = model(torch.stack(tensors)).float()
        norms = vectors.norm(dim=1, keepdim=True)
        if (vectors.shape != (len(tensors), contract["dimensions"])
                or not torch.isfinite(norms).all() or not (norms > 0).all()):
            raise ValueError("Invalid DINOv3 embedding")
        return (vectors / norms).tolist()


def process_photo(raw, runner):
    with decode_photo(raw) as image:
        try:
            ocr = read_ocr(image)
        except Exception:
            ocr = None
        try:
            vector, = encode_images([image], runner)
        except Exception:
            vector = None
        return {"ocr": ocr, "vector": vector, "width": image.width, "height": image.height,
                "sha256": hashlib.sha256(raw).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", type=Path)
    args = parser.parse_args()
    if not args.runner.is_absolute():
        parser.error("Pass the absolute path to the DINOv3 runner ZIP")
    try:
        result = process_photo(sys.stdin.buffer.read(MAX_BYTES + 1), args.runner)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        parser.exit(2, "Invalid JPEG or PNG photo\n")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
