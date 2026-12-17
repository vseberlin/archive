#!/usr/bin/env python3
"""Encode prepared, checksummed RGB views with DINOv3 on one Runpod GPU."""
import argparse
import hashlib
from importlib.metadata import version
import io
import json
import os
from pathlib import Path
import tempfile
import zipfile

import numpy as np
from PIL import Image
import timm
import torch
from safetensors.torch import load_file

MODEL = 'vit_small_patch16_dinov3.lvd1689m'
WEIGHTS = '2a1ec16ae28ffa07bc0ead0241ee7df9fc26451fe6f9f839b7b3afa0a906b040'
HERE = Path(__file__).resolve().parent
PRODUCER_FIELDS = {
    'torch', 'timm', 'device', 'torchvision', 'pillow', 'numpy', 'safetensors',
    'gpu', 'cuda', 'control_result',
}


def file_hash(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def checked_image(data, expected):
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError('Prepared PNG checksum mismatch')
    with Image.open(io.BytesIO(data)) as image:
        if (image.format, image.size, image.mode) != ('PNG', (256, 256), 'RGB'):
            raise ValueError('Expected a prepared 256-pixel RGB PNG')
        return torch.from_numpy(np.array(image)).permute(2, 0, 1)


def check_vectors(vectors, count):
    if (vectors.dtype != np.float32 or vectors.shape != (count, 384)
            or not np.isfinite(vectors).all()
            or not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-5, rtol=0)):
        raise ValueError('Invalid DINOv3 vectors')


class Encoder:
    def __init__(self, device):
        path = HERE / 'model.safetensors'
        if file_hash(path) != WEIGHTS:
            raise ValueError('Unexpected DINOv3 weight file')
        self.device = device
        torch.set_num_threads(1)
        torch.backends.mkldnn.enabled = False
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
        self.model = timm.create_model(MODEL, pretrained=False, num_classes=0,
                                       global_pool='token', img_size=256)
        self.model.load_state_dict(load_file(str(path), device='cpu'), strict=True)
        self.model.to(device).eval()
        self.mean = torch.tensor([.485, .456, .406], device=device).view(1, 3, 1, 1)
        self.std = torch.tensor([.229, .224, .225], device=device).view(1, 3, 1, 1)

    @torch.inference_mode()
    def encode(self, images):
        batch = torch.stack(images).to(self.device, dtype=torch.float32).div_(255)
        vectors = self.model((batch - self.mean) / self.std).float()
        values = torch.nn.functional.normalize(vectors, dim=1).cpu().numpy()
        check_vectors(values, len(images))
        return values


def controls(encoder):
    references = json.loads((HERE / 'controls.json').read_text())
    if len(references) != 3:
        raise ValueError('Expected three reference controls')
    images = [checked_image((HERE / r['image']).read_bytes(), r['sha256']) for r in references]
    values = encoder.encode(images)
    reference = np.array([r['vector'] for r in references], dtype=np.float32)
    check_vectors(reference, len(images))
    dots = np.sum(values * reference, axis=1)
    errors = np.max(np.abs(values - reference), axis=1)
    if np.min(dots) < .9999 or np.max(errors) > .002:
        raise ValueError(f'Pilot control comparison failed. Cosines {dots}, maximum errors {errors}')
    return {'controls': len(images), 'minimum_cosine': float(dots.min()),
            'maximum_component_error': float(errors.max())}


def verify_return(path, header, rows):
    with np.load(path, allow_pickle=False) as data:
        stored = json.loads(data['receipt'].item())
        if (stored.keys() != header.keys()
                or any(stored[k] != header[k] for k in header if k not in PRODUCER_FIELDS)):
            raise ValueError(f'Existing return has a different input or encoder configuration: {path}')
        comparison = stored['control_result']
        if (comparison['controls'] != 3 or not .9999 <= comparison['minimum_cosine'] <= 1.00001
                or not 0 <= comparison['maximum_component_error'] <= .002):
            raise ValueError(f'Existing return failed its reference controls: {path}')
        if data['keys'].tolist() != [r['key'] for r in rows] or data['image_sha256'].tolist() != [r['sha256'] for r in rows]:
            raise ValueError(f'Output row bindings differ: {path}')
        check_vectors(data['vectors'], len(rows))


def process(encoder, unit, packet, root, output, batch_size, runtime):
    name = packet['file']
    if Path(name).name != name or not name.endswith('.zip'):
        raise ValueError('Invalid input shard name')
    path = root / name
    if file_hash(path) != packet['sha256']:
        raise ValueError(f'Input checksum mismatch: {path}')
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        rows = manifest['rows']
        if (manifest['unit'] != unit or not rows or len(rows) != packet['rows']
                or len({r['key'] for r in rows}) != len(rows)):
            raise ValueError(f'Invalid row manifest: {path}')
        header = {**runtime, 'unit': unit, 'input': name, 'input_sha256': packet['sha256']}
        dest = output / unit / (path.stem + '.npz')
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            verify_return(dest, header, rows)
            return
        vectors = []
        for i in range(0, len(rows), batch_size):
            images = [checked_image(archive.read(r['image']), r['sha256']) for r in rows[i:i + batch_size]]
            vectors.append(encoder.encode(images))
    with tempfile.NamedTemporaryFile(dir=dest.parent, delete=False, suffix='.partial') as temp:
        staging = Path(temp.name)
        try:
            np.savez(temp, vectors=np.concatenate(vectors), keys=np.array([r['key'] for r in rows]),
                     image_sha256=np.array([r['sha256'] for r in rows]), receipt=np.array(json.dumps(header,sort_keys=True)))
            temp.flush()
            os.fsync(temp.fileno())
            verify_return(staging, header, rows)
            os.replace(staging, dest)
        finally:
            staging.unlink(missing_ok=True)
    print(f'{unit} {name} {len(rows)} vectors', flush=True)


def inventory_paths(args):
    if args.dataset is None:
        return args.inventory or []
    dataset = json.loads(args.dataset.read_bytes())
    if dataset.get('format') != 'archive-dinov3-runpod-dataset-v1':
        raise ValueError('Unexpected dataset format')
    root = args.dataset.resolve().parent
    paths = []
    for item in dataset['units']:
        path = (root / item['inventory']).resolve(strict=True)
        if not path.is_relative_to(root) or file_hash(path) != item['sha256']:
            raise ValueError(f'Unit inventory checksum mismatch: {path}')
        paths.append(path)
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--control-only', action='store_true')
    parser.add_argument('--device', choices=['cuda', 'cpu'], default='cuda')
    parser.add_argument('--batch-size', type=int, default=32)
    specs = parser.add_mutually_exclusive_group()
    specs.add_argument('--dataset', type=Path, help='Use every unit from the verified packet list')
    specs.add_argument('--inventory', action='append', type=Path, help='Select a unit inventory')
    parser.add_argument('--output-dir', type=Path)
    args = parser.parse_args()
    if args.batch_size < 1 or (not args.control_only and ((not args.inventory and not args.dataset) or not args.output_dir)):
        parser.error('Supply inventories and an output directory, or use --control-only')
    if args.device == 'cuda' and not torch.cuda.is_available():
        parser.error('CUDA is unavailable')
    encoder = Encoder(args.device)
    comparison = controls(encoder)
    print('Reference controls', json.dumps(comparison), flush=True)
    if args.control_only:
        return
    runtime = {'schema': 'dinov3-runpod-shard-1', 'encoder': MODEL, 'weights_sha256': WEIGHTS,
               'control_result': comparison,
               'torch': str(torch.__version__), 'timm': timm.__version__, 'device': args.device,
               'torchvision': version('torchvision'), 'pillow': version('Pillow'),
               'numpy': str(np.__version__), 'safetensors': version('safetensors'),
               'gpu': torch.cuda.get_device_name() if args.device == 'cuda' else None,
               'worker_sha256': file_hash(Path(__file__)), 'letterbox': [256, 256],
               'normalization': {'mean': [.485,.456,.406], 'std': [.229,.224,.225]},
               'tf32': False, 'reference_space': '8564782a790cec99613f5f15b7333ce5578d1901ebf05a229fc31ac3f99d8c6a',
               'cuda': torch.version.cuda, 'framing': 'prepared-letterbox-256-ImageNet-mean',
               'pooling': 'cls-token', 'dtype': 'float32', 'dimensions': 384,
               'control_reference_sha256': file_hash(HERE/'controls.json')}
    for path in inventory_paths(args):
        spec = json.loads(path.read_bytes())
        unit = spec['unit']
        if not unit or Path(unit).name != unit or unit in ('.','..'):
            raise ValueError(f'Invalid unit: {unit}')
        for packet in spec['shards']:
            process(encoder, unit, packet, path.parent, args.output_dir, args.batch_size, runtime)


if __name__ == '__main__':
    main()
