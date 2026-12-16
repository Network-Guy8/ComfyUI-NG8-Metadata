"""NG8 metadata nodes: lossless PNG and metadata-only ExifTool updates."""
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path, PureWindowsPath
import numpy as np
from PIL import Image, PngImagePlugin
import folder_paths

ROOT = Path(__file__).resolve().parent
TAG = '@Network_Guy8'

VIDEO_EXTENSIONS = {'.mp4', '.mov', '.m4v', '.3gp'}


def media_path(value, *, output_only=False):
    """Resolve links and validate before opening, copying, or tagging media."""
    output = Path(folder_paths.get_output_directory()).absolute()
    roots = [output]
    if not output_only:
        roots.append(Path(folder_paths.get_temp_directory()).absolute())
    allowed = {root.resolve() for root in roots}
    path = Path(value)
    win = PureWindowsPath(value)
    if (win.drive.startswith('\\\\') or (win.drive and not path.is_absolute())
            or '..' in win.parts or ':' in str(value)[len(win.drive):]):
        raise ValueError('Unsupported media path')
    candidate = (output / path) if not path.is_absolute() else path
    if not any(candidate.is_relative_to(root) for root in allowed.union(roots)):
        raise ValueError('Media must be inside the ComfyUI output or temp directory')
    resolved = candidate.resolve()
    if not any(resolved.is_relative_to(root) for root in allowed):
        raise ValueError('Media link leaves the allowed directory')
    return resolved


def exiftool():
    """Use the existing portable installation or a system executable."""
    name = 'exiftool.exe' if os.name == 'nt' else 'exiftool'
    local = ROOT / 'tools' / name
    if local.is_file() and os.access(local, os.X_OK):
        return str(local.resolve())
    installed = shutil.which(name)
    if installed and Path(installed).is_absolute():
        return str(Path(installed).resolve())
    raise RuntimeError('Install ExifTool from https://exiftool.org/ and add it to PATH '
                       'or place it in this node’s tools folder. Restart ComfyUI.')


def run_exiftool(path, *options, timeout=180):
    target = media_path(path)
    if not target.is_file():
        raise FileNotFoundError('Expected a regular media file')
    return subprocess.run(
        [exiftool(), '-config', '', *options, '--', str(target)],
        shell=False, capture_output=True, text=True, encoding='utf-8',
        errors='replace', timeout=timeout)


def stamp(path, creator, copyright_text, description):
    # ExifTool modifies metadata without decoding/re-encoding media.
    def tag_text(value):
        return value.replace('&', '&amp;').encode('ascii', 'xmlcharrefreplace').decode('ascii')

    creator, copyright_text, description = map(tag_text, (creator, copyright_text, description))
    cmd = ['-overwrite_original', '-m', '-charset', 'UTF8', '-E',
           '-Artist=' + creator,
           '-Copyright=' + copyright_text,
           '-Description=' + description,
           '-XMP-dc:Creator=' + creator,
           '-XMP-dc:Rights=' + copyright_text,
           '-XMP-dc:Description=' + description,
           '-QuickTime:Artist=' + creator,
           '-QuickTime:Copyright=' + copyright_text,
           '-QuickTime:Description=' + description]
    # Some tags are format-specific; unsupported tags can cause warnings.
    result = run_exiftool(path, *cmd)
    if result.returncode != 0:
        raise RuntimeError(f'ExifTool failed for {path}: {result.stderr or result.stdout}')

class NG8SaveImage:
    @classmethod
    def INPUT_TYPES(cls):
        return {'required': {'images': ('IMAGE',), 'filename_prefix': ('STRING', {'default': 'NG8'}),
                             'creator': ('STRING', {'default': TAG}),
                             'copyright': ('STRING', {'default': '© 2026 @Network_Guy8'}),
                             'description': ('STRING', {'default': 'AI-generated artwork'}),
                             'format': (['PNG', 'JPEG', 'WebP', 'TIFF'], {'default': 'PNG'}),
                             'color': (['RGB', 'RGBA', 'Grayscale'], {'default': 'RGB'}),
                             'bit_depth': (['8', '16'], {'default': '8'}),
                             'color_space': (['sRGB', 'Linear sRGB'], {'default': 'sRGB'}),
                             'srgb': ('BOOLEAN', {'default': True})}}
    RETURN_TYPES = ('IMAGE', 'STRING')
    RETURN_NAMES = ('image', 'saved_paths')
    FUNCTION = 'save'
    OUTPUT_NODE = True
    CATEGORY = 'NG8/Metadata'
    def save(self, images, filename_prefix, creator, copyright, description, format, color, bit_depth, color_space, srgb):
        outdir = Path(folder_paths.get_output_directory()).resolve()
        prefix = re.sub(r'[^\w. -]', '_', filename_prefix).strip(' .') or 'NG8'
        fmt = format.upper()
        depth = int(bit_depth)
        if depth == 16 and fmt in ('JPEG', 'WebP'):
            raise ValueError(f'{fmt} export only supports 8-bit per channel in this node. Choose PNG or TIFF for 16-bit.')
        if color == 'RGBA' and fmt == 'JPEG':
            raise ValueError('JPEG does not support alpha. Choose RGB/Grayscale or another format.')
        if color_space == 'Linear sRGB' and fmt in ('JPEG', 'WebP'):
            raise ValueError('Linear sRGB output is not supported for JPEG/WebP. Choose sRGB or PNG/TIFF.')
        paths = []
        for i, tensor in enumerate(images):
            values = np.clip(tensor.cpu().numpy(), 0.0, 1.0)
            if values.ndim != 3 or values.shape[-1] not in (1, 3, 4):
                raise ValueError('Expected H×W×1/3/4 image tensor')
            # ComfyUI IMAGE tensors conventionally contain sRGB-encoded values.
            if color_space == 'Linear sRGB' and srgb:
                rgb = values[..., :3]
                values = values.copy()
                values[..., :3] = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
            if values.shape[-1] == 1:
                rgb = np.repeat(values, 3, axis=-1)
                alpha = np.ones((*values.shape[:2], 1), dtype=values.dtype)
            else:
                rgb = values[..., :3]
                alpha = values[..., 3:4] if values.shape[-1] == 4 else np.ones((*values.shape[:2], 1), dtype=values.dtype)
            if color == 'Grayscale':
                values = (rgb[..., 0] * 0.2126 + rgb[..., 1] * 0.7152 + rgb[..., 2] * 0.0722)
            elif color == 'RGBA':
                values = np.concatenate((rgb, alpha), axis=-1)
            else:
                values = rgb
            depth = int(bit_depth)
            arr = np.rint(np.clip(values, 0, 1) * (65535 if depth == 16 else 255)).astype(np.uint16 if depth == 16 else np.uint8)
            meta = PngImagePlugin.PngInfo()
            meta.add_text('Creator', creator)
            meta.add_text('Copyright', copyright)
            meta.add_text('Description', description)
            meta.add_text('ColorSpace', color_space)
            if srgb and color_space == 'sRGB':
                meta.add_text('sRGB', 'true')
            ext = {'PNG': '.png', 'JPEG': '.jpg', 'WebP': '.webp', 'TIFF': '.tiff'}[fmt]
            fd, tmp = tempfile.mkstemp(prefix='ng8_', suffix=ext, dir=outdir)
            os.close(fd)
            try:
                if depth == 16 and color != 'Grayscale':
                    # OpenCV writes 16-bit PNG/TIFF RGB(A) without reducing depth.
                    try:
                        import cv2
                    except ImportError as exc:
                        raise RuntimeError('16-bit RGB/RGBA export requires opencv-python (cv2)') from exc
                    encoded = arr[..., [2, 1, 0, 3]] if color == 'RGBA' else arr[..., ::-1]
                    if not cv2.imwrite(tmp, encoded):
                        raise RuntimeError(f'OpenCV failed to write 16-bit {fmt}')
                else:
                    im = Image.fromarray(arr)
                    if fmt == 'PNG':
                        im.save(tmp, format='PNG', pnginfo=meta)
                    elif fmt == 'JPEG':
                        im.save(tmp, format='JPEG', quality=95, subsampling=0)
                    elif fmt == 'WebP':
                        im.save(tmp, format='WEBP', lossless=True)
                    elif fmt == 'TIFF':
                        im.save(tmp, format='TIFF', compression='tiff_lzw')
                stamp(tmp, creator, copyright, description)
                base = outdir / f'{prefix}_{i:05d}{ext}'
                target = base
                n = 1
                while target.exists():
                    target = outdir / f'{prefix}_{i:05d}_{n}{ext}'
                    n += 1
                os.replace(tmp, target)
                paths.append(str(target))
            finally:
                if os.path.exists(tmp): os.unlink(tmp)
        return {
            'ui': {
                'images': [
                    {'filename': Path(path).name, 'subfolder': '', 'type': 'output'}
                    for path in paths
                ]
            },
            'result': (images, '\n'.join(paths))
        }

class NG8TagVideo:
    @classmethod
    def INPUT_TYPES(cls):
        return {'required': {'video_path': ('STRING', {'default': '', 'multiline': False}),
                             'creator': ('STRING', {'default': TAG}),
                             'copyright': ('STRING', {'default': '© 2026 @Network_Guy8'}),
                             'description': ('STRING', {'default': 'AI-generated video'}),
                             'suffix': ('STRING', {'default': '_NG8'})}}
    RETURN_TYPES = ('STRING',)
    RETURN_NAMES = ('output_path',)
    FUNCTION = 'tag'
    OUTPUT_NODE = True
    CATEGORY = 'NG8/Metadata'
    def tag(self, video_path, creator, copyright, description, suffix):
        p = media_path(video_path.strip().strip('"'))
        if not p.is_file(): raise FileNotFoundError(f'Video does not exist: {p}')
        if p.suffix.lower() not in VIDEO_EXTENSIONS:
            raise ValueError('Supported video formats: MP4, MOV, M4V, 3GP')
        clean_suffix = re.sub(r'[^\w-]', '_', suffix) or '_NG8'
        target = p.with_name(p.stem + clean_suffix + p.suffix)
        n = 1
        while os.path.lexists(target):
            target = p.with_name(f'{p.stem}{clean_suffix}_{n}{p.suffix}')
            n += 1
        out = target.open('xb')
        try:
            with out, p.open('rb') as source:
                shutil.copyfileobj(source, out)
            stamp(target, creator, copyright, description)
        except Exception:
            target.unlink(missing_ok=True)
            raise
        return (str(target),)

NODE_CLASS_MAPPINGS = {'NG8SaveImage': NG8SaveImage, 'NG8TagVideo': NG8TagVideo}
NODE_DISPLAY_NAME_MAPPINGS = {'NG8SaveImage': 'NG8 Save Image + Creator Metadata', 'NG8TagVideo': 'NG8 Tag Existing Video (No Re-encode)'}


class NG8SaveVideo:
    """Save a native ComfyUI VIDEO and apply metadata after the initial encode."""
    @classmethod
    def INPUT_TYPES(cls):
        return {'required': {
            'video': ('VIDEO',),
            'filename_prefix': ('STRING', {'default': 'video/NG8'}),
            'format': (['auto', 'mp4', 'mkv', 'webm'], {'default': 'auto'}),
            'codec': (['auto', 'h264', 'av1'], {'default': 'auto'}),
            'creator': ('STRING', {'default': TAG}),
            'copyright': ('STRING', {'default': '© 2026 @Network_Guy8'}),
            'description': ('STRING', {'default': 'AI-generated video'}),
        }, 'optional': {'crf': ('INT', {'default': 10, 'min': 0, 'max': 51, 'step': 1})}}
    RETURN_TYPES = ('VIDEO', 'STRING')
    RETURN_NAMES = ('video', 'saved_path')
    FUNCTION = 'save'
    OUTPUT_NODE = True
    CATEGORY = 'NG8/Metadata'

    def save(self, video, filename_prefix, format, codec, creator, copyright, description, crf=None):
        # Native ComfyUI VIDEO API: Create Video -> VIDEO -> save_to.
        # Saving raw frames encodes once; metadata stamping never re-encodes.
        from comfy_api.latest import Types
        width, height = video.get_dimensions()
        if PureWindowsPath(filename_prefix).anchor:
            raise ValueError('Use an output-relative video prefix')
        media_path(filename_prefix, output_only=True)
        output_dir, name, counter, subfolder, _ = folder_paths.get_save_image_path(
            filename_prefix, folder_paths.get_output_directory(), width, height)
        # Match native Save Video's format and codec choices. ExifTool can
        # reliably write creator metadata to MP4, not MKV/WebM.
        chosen_format = 'mp4' if format == 'auto' else format
        if chosen_format != 'mp4':
            raise ValueError('NG8 creator metadata currently supports MP4 only. Select mp4 or auto; MKV/WebM cannot be tagged reliably with ExifTool.')
        filename = f'{name}_{counter:05d}.{chosen_format}'
        output_dir = media_path(output_dir, output_only=True)
        path = output_dir / filename
        if path.name != filename or PureWindowsPath(filename).name != filename:
            raise ValueError('Invalid video filename')
        media_path(path, output_only=True)
        # Check tool availability before spending time encoding.
        exiftool()
        if os.path.lexists(path):
            raise FileExistsError(f'Refusing to overwrite existing video: {path}')
        try:
            video.save_to(str(path), format=Types.VideoContainer(chosen_format),
                          codec=Types.VideoCodec(codec), metadata=None, crf=crf)
            stamp(path, creator, copyright, description)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        # Match the standard ComfyUI video preview payload. Keep the VIDEO
        # passthrough so existing downstream connections remain usable.
        preview = {'filename': filename, 'subfolder': subfolder, 'type': 'output', 'format': f'video/{chosen_format}'}
        return {'ui': {'videos': [preview], 'gifs': [preview]}, 'result': (video, str(path))}

NODE_CLASS_MAPPINGS['NG8SaveVideo'] = NG8SaveVideo
NODE_DISPLAY_NAME_MAPPINGS['NG8SaveVideo'] = 'NG8 Save Video + Creator Metadata (VIDEO)'


class NG8TagVHSVideo:
    """Tag the completed file from VideoHelperSuite Video Combine's VHS_FILENAMES output."""
    @classmethod
    def INPUT_TYPES(cls):
        return {'required': {
            'filenames': ('VHS_FILENAMES',),
            'creator': ('STRING', {'default': TAG}),
            'copyright': ('STRING', {'default': '© 2026 @Network_Guy8'}),
            'description': ('STRING', {'default': 'AI-generated video'}),
        }}
    RETURN_TYPES = ('STRING',)
    RETURN_NAMES = ('saved_paths',)
    FUNCTION = 'tag'
    OUTPUT_NODE = True
    CATEGORY = 'NG8/Metadata'

    def tag(self, filenames, creator, copyright, description):
        # VHS_FILENAMES is typically (save_output_bool, [filepaths]) in VHS,
        # but accommodate other tuple/list/dict shapes without assuming a path
        # is a plain STRING. Never scan arbitrary directories for 'latest' files.
        def flatten(obj):
            if isinstance(obj, (str, os.PathLike)):
                yield os.fspath(obj)
            elif isinstance(obj, dict):
                for key in ('filenames', 'files', 'paths', 'output', 'gifs'):
                    if key in obj:
                        yield from flatten(obj[key])
            elif isinstance(obj, (tuple, list)):
                for item in obj:
                    yield from flatten(item)

        candidates = list(dict.fromkeys(flatten(filenames)))
        if not candidates:
            raise ValueError('VideoHelperSuite returned no filenames. Set Video Combine save_output=true.')
        source_paths = []
        for raw in candidates:
            if Path(raw).suffix.lower() not in VIDEO_EXTENSIONS:
                continue
            path = media_path(raw)
            # VideoHelperSuite can report the base MP4 even when muxing audio
            # actually saved <stem>-audio.mp4. Prefer the audio-bearing final
            # file when present, and never guess unrelated files or directories.
            audio_path = path.with_name(path.stem + '-audio' + path.suffix)
            if not path.stem.endswith('-audio') and media_path(audio_path).is_file():
                path = media_path(audio_path)
            if not path.is_file():
                raise FileNotFoundError(
                    f'VideoHelperSuite video does not exist: {path} '
                    f'(also checked {audio_path})')
            if path.suffix.lower() not in VIDEO_EXTENSIONS:
                raise ValueError('Unsupported video target')
            source_paths.append(path)
        if not source_paths:
            raise ValueError('No supported MP4/MOV video found in VideoHelperSuite Filenames. Select video/h264-mp4 and save_output=true.')
        # Stage metadata changes in a temporary file beside the original, then
        # atomically replace it. A failed metadata write leaves the original intact.
        exiftool()
        results = []
        for source in dict.fromkeys(source_paths):
            fd, staged_name = tempfile.mkstemp(prefix='.ng8_tag_', suffix=source.suffix, dir=str(source.parent))
            os.close(fd)
            staged = Path(staged_name)
            verified = False
            try:
                shutil.copy2(source, staged)
                stamp(staged, creator, copyright, description)
                check = run_exiftool(staged, '-s3', '-XMP-dc:Creator',
                                     '-QuickTime:Artist', timeout=60)
                if check.returncode != 0 or creator not in check.stdout:
                    raise RuntimeError(f'NG8 could not verify creator metadata on {source}: {check.stderr or check.stdout}')
                verified = True
                # Retry replacement if Windows temporarily locks the MP4.
                import time
                for attempt in range(10):
                    try:
                        os.replace(staged, source)
                        break
                    except PermissionError:
                        if attempt == 9:
                            raise
                        time.sleep(1.5)
                results.append(str(source))
            finally:
                # Preserve verified tagged video if replacement failed.
                if staged.exists():
                    if verified:
                        print(f"[NG8 Metadata] Preserved tagged video: {staged}")
                    else:
                        staged.unlink(missing_ok=True)
        return ('\n'.join(results),)

NODE_CLASS_MAPPINGS['NG8TagVHSVideo'] = NG8TagVHSVideo
NODE_DISPLAY_NAME_MAPPINGS['NG8TagVHSVideo'] = 'NG8 Tag VHS Video In Place (No Re-encode)'
