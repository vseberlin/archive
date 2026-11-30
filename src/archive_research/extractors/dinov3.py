"""Positioned DINOv3 image embeddings from explicitly bound local weights."""
import importlib.metadata

from ..contracts import Recipe, Source, require
from ..imaging import RENDER_POLICY, display_rgb
from . import visual_features


EXTRACTOR = 'dinov3'
MODEL = 'vit_small_patch16_dinov3.lvd1689m'


def recipe_for(task):
    from ..runner import tool_version

    settings = {'dpi': 150, 'clockwise': 0, 'threads': 2, 'view_geometry': True,
                **task.get('settings', {})}
    require(set(settings) - {'region_origin'} == {'dpi', 'clockwise', 'threads', 'view_geometry', 'model'},
            'Bind an explicit local DINOv3 model and use supported settings')
    require(type(settings['dpi']) is int and 72 <= settings['dpi'] <= 600 and
            type(settings['clockwise']) is int and settings['clockwise'] in (0, 90, 180, 270),
            'Invalid DINOv3 preparation settings')
    require(type(settings['threads']) is int and 1 <= settings['threads'] <= 8, 'Invalid thread count')
    require(settings['view_geometry'] is True, 'DINOv3 requires source view geometry')
    model = Source(**settings['model'])
    require(bool(model.sha256), 'Fingerprint the local DINOv3 safetensors model')
    dependencies = {name: importlib.metadata.version(name) for name in
                    ('torch', 'torchvision', 'timm', 'safetensors', 'Pillow', 'numpy')}
    dependencies['pdftoppm'] = tool_version(['pdftoppm', '-v'])
    return Recipe.create(EXTRACTOR, '1', settings=settings, preparation=RENDER_POLICY,
                         encoder=MODEL, dimensions=384, device='cpu', mkldnn=False,
                         preprocessing={'size': 256, 'resize': 'bicubic-longest-edge', 'crop': 'letterbox',
                                        'padding': 'rounded-normalization-mean', 'pooling': 'cls-token',
                                        'mean': [.485, .456, .406], 'std': [.229, .224, .225]},
                         dependencies=dependencies)


def validate_inputs(roots, work, task, recipe):
    visual_features.validate_inputs(roots, work, task, recipe)


class Encoder:
    """One offline CPU model shared across whole images and selected regions."""

    def __init__(self, roots, recipe):
        import timm
        import torch
        from safetensors import SafetensorError
        from safetensors.torch import load_file
        from torchvision import transforms

        self.roots, self.recipe, self.torch = roots, recipe, torch
        self.config = recipe.record()['parameters']
        self.settings = self.config['settings']
        self.model_source = Source(**self.settings['model'])
        path = roots.source(self.model_source, verify_hash=True)
        torch.set_num_threads(self.settings['threads'])
        torch.backends.mkldnn.enabled = False
        self.preprocessing = self.config['preprocessing']
        size = self.preprocessing['size']
        # timm defaults to average pooling for this checkpoint; DINOv3 uses CLS.
        self.model = timm.create_model(MODEL, pretrained=False, num_classes=0,
                                      global_pool='token', img_size=size)
        try:
            self.model.load_state_dict(load_file(str(path), device='cpu'), strict=True)
        except (RuntimeError, SafetensorError) as error:
            raise ValueError('DINOv3 weights do not match the local encoder') from error
        roots.source(self.model_source)
        self.model.eval()
        self.transform = transforms.Compose([
            transforms.ToTensor(),
            transforms.Normalize(mean=self.preprocessing['mean'], std=self.preprocessing['std']),
        ])

    def encode_images(self, images):
        from PIL import Image, ImageOps

        size = self.preprocessing['size']
        padding = tuple(round(value * 255) for value in self.preprocessing['mean'])
        tensors = []
        for image in images:
            rgb, _ = display_rgb(image)
            with rgb, ImageOps.pad(rgb, (size, size), method=Image.Resampling.BICUBIC, color=padding) as framed:
                tensors.append(self.transform(framed))
        require(bool(tensors), 'Supply at least one image for DINOv3')
        with self.torch.inference_mode():
            vectors = self.model(self.torch.stack(tensors)).float()
            require(vectors.shape == (len(tensors), self.config['dimensions']), 'Unexpected DINOv3 dimensions')
            norms = vectors.norm(dim=1, keepdim=True)
            require(self.torch.isfinite(norms).all().item() and (norms > 0).all().item(),
                    'Invalid DINOv3 embedding')
            vectors = vectors / norms
        self.roots.source(self.model_source)
        return vectors.numpy()


def extract(image_path, roots, recipe, encoder=None, *, page=None, transform=None):
    encoder = encoder if encoder is not None else Encoder(roots, recipe)
    return visual_features.extract(image_path, roots, recipe, encoder=encoder, page=page, transform=transform)
