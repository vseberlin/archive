"""Local Grounding DINO region proposals for explicitly selected photographs."""
from collections import defaultdict
from dataclasses import asdict
import hashlib
import importlib.metadata
import math
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time

from ..contracts import Recipe, Source, encoded, require
from ..geometry import source_region
from ..imaging import RENDER_POLICY
from .document_layout import offline_inference


DEFAULT_PROMPTS = ('building', 'machine', 'vehicle', 'sign', 'nameplate', 'gauge', 'control panel')
REQUIRED_MODEL_FILES = {'config.json', 'model.safetensors', 'preprocessor_config.json', 'tokenizer.json'}
OPTIONAL_MODEL_FILES = {'tokenizer_config.json', 'special_tokens_map.json', 'vocab.txt',
                        'processor_config.json', 'added_tokens.json'}
MAX_INPUT_EDGE = 1600


def validate_model(model):
    require(isinstance(model, dict) and REQUIRED_MODEL_FILES <= set(model)
            <= REQUIRED_MODEL_FILES | OPTIONAL_MODEL_FILES,
            'Bind the local Grounding DINO config, processor, tokenizer and safetensors files')
    sources = {name: Source(**value) for name, value in model.items()}
    require(all(source.sha256 for source in sources.values()), 'Fingerprint every Grounding DINO model file')
    require(len({(source.root, source.path) for source in sources.values()}) == len(sources),
            'Each Grounding DINO model filename needs its own source file')
    return sources


def recipe_for(task):
    from ..runner import tool_version

    defaults = {'dpi': 150, 'clockwise': 0, 'threads': 2, 'prompts': list(DEFAULT_PROMPTS),
                'views': 'whole-and-tiles', 'tile': 1024, 'overlap': 256, 'max_tiles': 16,
                'timeout': 480, 'box_threshold': .35, 'text_threshold': .25, 'duplicate_iou': .5,
                'short_edge': None, 'long_edge': None}
    settings = {**defaults, **task.get('settings', {})}
    require(set(settings) == defaults.keys() | {'model'}, 'Unknown object detector setting or missing model')
    validate_model(settings['model'])
    prompts = settings['prompts']
    require(isinstance(prompts, list) and 1 <= len(prompts) <= 24 and
            all(isinstance(p, str) and p == ' '.join(p.split()) and
                re.fullmatch(r'[\w][\w -]{0,63}', p) for p in prompts) and
            len({p.casefold() for p in prompts}) == len(prompts),
            'Supply distinct short phrases without sentence punctuation')
    require(settings['views'] in ('whole', 'whole-and-tiles'), 'Unknown object detection view mode')
    require(type(settings['clockwise']) is int and settings['clockwise'] in (0, 90, 180, 270),
            'Invalid object detection rotation')
    require(type(settings['tile']) is int and 320 <= settings['tile'] <= 8192,
            'Invalid object detection tile')
    for name, low, high in (('dpi', 72, 600), ('threads', 1, 8),
                            ('overlap', 1, settings['tile'] - 1), ('max_tiles', 1, 64),
                            ('timeout', 1, 1800)):
        require(type(settings[name]) is int and low <= settings[name] <= high, 'Invalid object detection ' + name)
    short, long = settings['short_edge'], settings['long_edge']
    require((short is None and long is None) or
            (type(short) is int and type(long) is int and 224 <= short <= long <= MAX_INPUT_EDGE),
            'Supply both processor resize edges within the CPU trial bounds')
    for name in ('box_threshold', 'text_threshold', 'duplicate_iou'):
        require(type(settings[name]) in (float, int) and 0 < settings[name] < 1,
                'Invalid object detection ' + name)
    return Recipe.create(
        'object-regions', '2', settings=settings, preparation=RENDER_POLICY,
        detector='transformers-grounding-dino', device='cpu', dtype='float32', mkldnn=False,
        checkpoint_loading='verified local safetensors; reject missing, mismatched or unreadable weights',
        postprocessing='grounded phrases; exact nonempty phrase and cross-view IoU suppression',
        tile_order='row-major with final-edge anchoring',
        dependencies={**{name: importlib.metadata.version(name) for name in (
            'Pillow', 'numpy', 'torch', 'torchvision', 'transformers', 'safetensors',
            'tokenizers', 'huggingface-hub')}, 'pdftoppm': tool_version(['pdftoppm', '-v'])})


def validate_inputs(roots, work, task, recipe):
    for source in validate_model(recipe.record()['parameters']['settings']['model']).values():
        roots.source(source, verify_hash=True)


class Encoder:
    """Verify staged assets and reject incomplete checkpoints before enabling inference."""

    def __init__(self, files, threads, scratch):
        import torch
        from safetensors import SafetensorError
        from transformers import AutoProcessor, GroundingDinoForObjectDetection

        torch.set_num_threads(threads)
        torch.backends.mkldnn.enabled = False
        # Asset basenames on disk may be prefixed. Stage only the explicitly
        # bound files under the names used by Transformers' local resolver.
        model_path, model_source = files['model.safetensors']
        with (
            tempfile.TemporaryDirectory(dir=scratch, prefix='grounding-dino-') as local,
            os.fdopen(os.open(model_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as weights,
        ):
            directory = Path(local)
            info = os.fstat(weights.fileno())
            bound_stamp = (model_source.size_bytes, model_source.mtime_ns)
            require(stat.S_ISREG(info.st_mode) and (info.st_size, info.st_mtime_ns) == bound_stamp,
                    'Grounding DINO checkpoint changed before pinning')
            digest = hashlib.file_digest(weights, 'sha256').hexdigest()
            require(digest == model_source.sha256, 'Grounding DINO model content changed: model.safetensors')
            # Transformers may retain mmap-backed tensors. Refer to the pinned
            # original so removing the alias never unlinks a mapped FUSE file.
            pinned = Path('/proc/self/fd') / str(weights.fileno())
            require(pinned.is_file(), 'Grounding DINO checkpoint pinning requires Linux procfs')
            (directory / 'model.safetensors').symlink_to(pinned)
            for name, (path, source) in files.items():
                if name == 'model.safetensors':
                    continue
                staged = directory / name
                shutil.copyfile(path, staged)
                with staged.open('rb') as handle:
                    digest = hashlib.file_digest(handle, 'sha256').hexdigest()
                require(digest == source.sha256, 'Grounding DINO model content changed: ' + name)
            self.processor = AutoProcessor.from_pretrained(
                directory, local_files_only=True, trust_remote_code=False, use_fast=False)
            try:
                model, loading = GroundingDinoForObjectDetection.from_pretrained(
                    directory, local_files_only=True, use_safetensors=True, torch_dtype=torch.float32,
                    attn_implementation='eager', disable_custom_kernels=True,
                    use_pretrained_backbone=False, output_loading_info=True)
            except SafetensorError as error:
                raise ValueError(f'Grounding DINO checkpoint could not be read: {error}') from error
            for field in ('missing_keys', 'mismatched_keys', 'error_msgs'):
                issues = loading.get(field)
                require(not issues, f'Grounding DINO checkpoint {field}: {str(issues)[:750]}')
            self.unused_checkpoint_keys = sorted(loading.get('unexpected_keys', []))
            self.model = model.to('cpu').eval()
            after = os.fstat(weights.fileno())
            require((after.st_size, after.st_mtime_ns) == bound_stamp,
                    'Grounding DINO checkpoint changed while loading')
        self.torch = torch

    def resize_for(self, settings):
        processor = self.processor.image_processor
        size = processor.size
        if settings['short_edge'] is not None:
            size = {'shortest_edge': settings['short_edge'], 'longest_edge': settings['long_edge']}
        require(processor.do_resize and set(size) == {'shortest_edge', 'longest_edge'} and
                0 < size['shortest_edge'] <= size['longest_edge'] <= MAX_INPUT_EDGE,
                'Grounding DINO processor requires a bounded resize policy')
        return size

    def detect(self, image, settings):
        size = self.resize_for(settings)
        prompt = '. '.join(settings['prompts']).lower() + '.'
        inputs = self.processor(images=image, text=prompt, size=size, return_tensors='pt')
        require(inputs.input_ids.shape[-1] <= self.model.config.max_text_len,
                'Grounding DINO prompt tokens exceed the model limit')
        height, width = inputs.pixel_values.shape[-2:]
        require(0 < min(height, width) <= max(height, width) <= size['longest_edge'],
                'Grounding DINO processor output exceeds the resize bound')
        with self.torch.inference_mode():
            outputs = self.model(**inputs)
        result = self.processor.post_process_grounded_object_detection(
            outputs, inputs.input_ids, threshold=settings['box_threshold'],
            text_threshold=settings['text_threshold'], target_sizes=[(image.height, image.width)])[0]
        phrases = result['text_labels'] if 'text_labels' in result else result['labels']
        detections = zip(result['boxes'].tolist(), result['scores'].tolist(), phrases, strict=True)
        return list(detections), [width, height]


def _tile_grid(width, height, tile, step):
    columns = 1 + (max(0, width - tile) + step - 1) // step
    rows = 1 + (max(0, height - tile) + step - 1) // step
    return columns, rows


def _phrase_key(phrase):
    return ' '.join(phrase.casefold().strip(' .').split())


def _iou(a, b):
    x, y, w, h = (a[key] for key in ('x', 'y', 'width', 'height'))
    u, v, s, t = (b[key] for key in ('x', 'y', 'width', 'height'))
    intersection = max(0, min(x + w, u + s) - max(x, u)) * max(0, min(y + h, v + t) - max(y, v))
    return intersection / (w * h + s * t - intersection)


def _merge(views, threshold):
    kept = []
    by_phrase = defaultdict(list)
    detections = (candidate for view in views for candidate in view['detections'])
    for candidate in sorted(detections, key=lambda item: -item['score']):
        phrase = _phrase_key(candidate['phrase'])
        if phrase:
            duplicate = next((prior for prior in by_phrase[phrase]
                              if prior['view_id'] != candidate['view_id'] and
                              _iou(candidate['region'], prior['region']) >= threshold), None)
            if duplicate is not None:
                candidate['duplicate_of'] = duplicate['id']
                continue
            by_phrase[phrase].append(candidate)
        kept.append(candidate)
    return kept


def _detect_rgb(image, settings, detect):
    if image.mode == 'RGB':
        return detect(image, settings)
    with image.convert('RGB') as rgb:
        return detect(rgb, settings)


def scan(image, page, transform, settings, detect):
    """Run the overview and bounded native crops, retaining every processed view."""
    width, height = image.size
    tile, step = settings['tile'], settings['tile'] - settings['overlap']
    columns, rows = _tile_grid(width, height, tile, step)
    requested_tiles = columns * rows if settings['views'] == 'whole-and-tiles' and max(width, height) > tile else 0
    selected_tiles = min(requested_tiles, settings['max_tiles'])
    prompts = {_phrase_key(phrase): phrase for phrase in settings['prompts']}
    views = []
    stopped = 'budget' if selected_tiles < requested_tiles else None
    deadline = time.monotonic() + settings['timeout']
    require((width, height) == (transform.width, transform.height), 'Object detection image geometry differs')
    for index in range(-1, selected_tiles):
        if time.monotonic() >= deadline:
            stopped = 'timeout'
            break
        if index == -1:
            view_id, kind = 'whole', 'whole'
            x, y, w, h = 0, 0, width, height
        else:
            row, column = divmod(index, columns)
            view_id, kind = f'tile-{row}-{column}', 'tile'
            x = min(column * step, max(0, width - tile))
            y = min(row * step, max(0, height - tile))
            w, h = min(tile, width), min(tile, height)
        if kind == 'whole':
            predictions, input_size = _detect_rgb(image, settings, detect)
        else:
            with image.crop((x, y, x + w, y + h)) as crop:
                predictions, input_size = _detect_rgb(crop, settings, detect)
        detections = []
        for (left, top, right, bottom), score, phrase in predictions:
            if not all(math.isfinite(value) for value in (left, top, right, bottom, score)):
                continue
            x0, y0, x1, y1 = max(0, left), max(0, top), min(w, right), min(h, bottom)
            if x1 <= x0 or y1 <= y0 or not settings['box_threshold'] < score <= 1:
                continue
            region = source_region((x + x0, y + y0, x1 - x0, y1 - y0), transform, page)
            detections.append({'id': f'{view_id}:{len(detections)}', 'view_id': view_id,
                               'region': asdict(region), 'score': score, 'phrase': phrase,
                               'prompt': prompts.get(_phrase_key(phrase)),
                               'clipped_to_view': (x0, y0, x1, y1) != (left, top, right, bottom)})
        views.append({'id': view_id, 'kind': kind, 'prepared_box': [x, y, w, h],
                      'region': asdict(source_region((x, y, w, h), transform, page)),
                      'model_input_size': input_size, 'detections': detections})
    coverage = {'views_processed': len(views), 'views_requested': 1 + requested_tiles,
                'tiles_processed': max(0, len(views) - 1), 'tiles_requested': requested_tiles,
                'scan_complete': len(views) == 1 + requested_tiles, 'stopped': stopped}
    return views, _merge(views, settings['duplicate_iou']), coverage


def extract(path, page, transform, roots, recipe, *, scratch, encoders=None):
    from PIL import Image

    settings = recipe.record()['parameters']['settings']
    sources = validate_model(settings['model'])
    files = {name: (roots.source(source), source) for name, source in sources.items()}
    identity = ('object-regions', tuple(sorted((name, source.sha256) for name, source in sources.items())),
                settings['threads'])
    encoder = encoders.get(identity) if encoders is not None else None
    with offline_inference():
        if encoder is None:
            if encoders is not None:
                encoders.clear()
            try:
                encoder = Encoder(files, settings['threads'], scratch)
            except RuntimeError as error:
                raise ValueError(f'Grounding DINO model loading failed: {error}') from error
            if encoders is not None:
                encoders[identity] = encoder
        try:
            size = encoder.resize_for(settings)
            with Image.open(path) as image:
                views, regions, coverage = scan(image, page, transform, settings, encoder.detect)
        except RuntimeError as error:
            if encoders is not None:
                encoders.pop(identity, None)
            raise ValueError(f'Grounding DINO inference failed: {error}') from error
    for source in sources.values():
        roots.source(source)
    feature = {'kind': 'object-regions', 'regions': regions, 'views': views, 'coverage': coverage,
               'prompts': settings['prompts'], 'thresholds': {name: settings[name] for name in (
                   'box_threshold', 'text_threshold', 'duplicate_iou')},
               'processor_resize': {'short_edge': size['shortest_edge'], 'long_edge': size['longest_edge']},
               'limitations': ['Unreviewed region proposals from text prompts.',
                               'A processed view records coverage of inference only.']}
    if encoder.unused_checkpoint_keys:
        feature['unused_checkpoint_keys'] = encoder.unused_checkpoint_keys
    return (encoded(feature) + '\n').encode(), feature
