"""Model registry, machine profiles and ONNX Runtime sessions for the optional video pipeline.

``models.json`` lists every adopted model with its license, pinned source URL, size and SHA-256.
``fetch_models`` downloads the files into a git-ignored folder (``video_ai/models`` or
``$VIDEO_AI_MODELS_DIR``) and refuses any file whose checksum does not match.

``profiles.json`` describes how hard a machine can work: execution providers in order of
preference, CPU threads and the frame step. ``auto`` picks the first profile whose provider
onnxruntime reports, so the same command runs on a laptop CPU, a Windows DirectML GPU or an
NVIDIA CUDA box. Only the session helpers import onnxruntime; everything else is stdlib.
"""

import hashlib
import os
import platform
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

from video_ai.common import REPO_ROOT, read_json

MODELS_JSON = REPO_ROOT / 'video_ai' / 'models.json'
PROFILES_JSON = REPO_ROOT / 'video_ai' / 'profiles.json'
DEFAULT_MODELS_DIR = REPO_ROOT / 'video_ai' / 'models'
MODELS_DIR_ENV = 'VIDEO_AI_MODELS_DIR'
PROFILE_ENV = 'VIDEO_AI_PROFILE'
INSTALL_HINT = (
    'the video pipeline needs its optional dependencies: '
    'pip install -r requirements-video.txt (see video_ai/README.md)'
)


def models_dir():
    """Return the local weights folder: ``$VIDEO_AI_MODELS_DIR`` or ``video_ai/models``."""
    override = os.environ.get(MODELS_DIR_ENV)
    return Path(override) if override else DEFAULT_MODELS_DIR


def load_registry(path=MODELS_JSON):
    """Return ``{model_id: entry}`` from models.json.

    Raises:
        ValueError: A model entry lacks files, a URL, a size or a 64-hex SHA-256.
    """
    data = read_json(path)
    models = data.get('models') if isinstance(data, dict) else None
    if not isinstance(models, dict) or not models:
        raise ValueError(f'{path}: expected a non-empty "models" object')
    for model_id, entry in models.items():
        files = entry.get('files') if isinstance(entry, dict) else None
        if not isinstance(files, list) or not files:
            raise ValueError(f'{path}: model {model_id} has no files')
        for item in files:
            sha = item.get('sha256', '')
            if (
                not isinstance(item.get('name'), str)
                or not str(item.get('url', '')).startswith('https://')
                or not isinstance(item.get('size'), int)
                or len(sha) != 64
                or any(c not in '0123456789abcdef' for c in sha)
            ):
                raise ValueError(f'{path}: model {model_id} has an incomplete file entry {item}')
        if not entry.get('license'):
            raise ValueError(f'{path}: model {model_id} has no license')
    return models


def load_profiles(path=PROFILES_JSON):
    """Return the parsed profiles.json document.

    Raises:
        ValueError: No profiles, or an ``auto`` rule names an unknown profile.
    """
    data = read_json(path)
    profiles = data.get('profiles') if isinstance(data, dict) else None
    if not isinstance(profiles, dict) or not profiles:
        raise ValueError(f'{path}: expected a non-empty "profiles" object')
    for name, profile in profiles.items():
        step = profile.get('frame_step')
        if type(step) is not int or step < 1:
            raise ValueError(f'{path}: profile {name} needs frame_step >= 1')
        if not profile.get('providers'):
            raise ValueError(f'{path}: profile {name} lists no providers')
    for _, target in data.get('auto', []):
        if target not in profiles:
            raise ValueError(f'{path}: auto rule names unknown profile {target!r}')
    return data


def select_profile(profiles_doc, name, available_providers):
    """Resolve a profile name (``auto`` included) against the providers onnxruntime offers.

    Args:
        profiles_doc (dict): From ``load_profiles``.
        name (str | None): A profile name, ``auto`` or None (``$VIDEO_AI_PROFILE``, else the
            file's default).
        available_providers (list[str]): ``onnxruntime.get_available_providers()``.

    Returns:
        tuple[str, dict, list[str]]: Profile name, profile, and the providers it will use (its
            preferences that are available, in order).

    Raises:
        ValueError: Unknown profile, or none of its providers is available.
    """
    name = name or os.environ.get(PROFILE_ENV) or profiles_doc.get('default', 'auto')
    profiles = profiles_doc['profiles']
    if name == 'auto':
        name = next(
            (
                target
                for provider, target in profiles_doc.get('auto', [])
                if provider in available_providers
            ),
            None,
        )
        if name is None:
            raise ValueError(f'no profile matches the available providers {available_providers}')
    if name not in profiles:
        raise ValueError(f'unknown profile {name!r}; choose from: auto, {", ".join(profiles)}')
    profile = profiles[name]
    providers = [p for p in profile['providers'] if p in available_providers]
    if not providers:
        raise ValueError(
            f'profile {name} needs one of {profile["providers"]}, '
            f'but onnxruntime offers {available_providers}'
        )
    return name, profile, providers


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def model_files(model_id, registry=None, directory=None):
    """Return ``{file name: local path}`` for a registered model (files may not exist yet)."""
    registry = registry or load_registry()
    if model_id not in registry:
        raise ValueError(f'unknown model {model_id!r}; registered: {", ".join(registry)}')
    base = Path(directory or models_dir())
    return {item['name']: base / item['name'] for item in registry[model_id]['files']}


def verify_model(model_id, registry=None, directory=None):
    """Return a list of problems with a model's local files (empty when all match)."""
    registry = registry or load_registry()
    problems = []
    paths = model_files(model_id, registry, directory)
    for item in registry[model_id]['files']:
        path = paths[item['name']]
        if not path.is_file():
            problems.append(f'{path} is missing; run: python -m video_ai fetch-models')
        elif path.stat().st_size != item['size'] or _sha256(path) != item['sha256']:
            problems.append(f'{path} does not match its SHA-256 in models.json')
    return problems


def fetch_models(
    model_ids=None, registry=None, directory=None, force=False, opener=None, log=print
):
    """Download registered model files, verifying size and SHA-256 before keeping them.

    Args:
        model_ids (list[str] | None): Models to fetch (default: all registered).
        registry (dict | None): From ``load_registry`` (tests pass their own).
        directory (str | Path | None): Target folder (default: ``models_dir()``).
        force (bool): Download again even when a verified copy exists.
        opener (callable | None): ``url -> binary file-like`` (tests); urllib by default.
        log (callable): Progress printer.

    Raises:
        ValueError: A download does not match its recorded size or checksum.
    """
    registry = registry or load_registry()
    base = Path(directory or models_dir())
    base.mkdir(parents=True, exist_ok=True)
    opener = opener or (lambda url: urllib.request.urlopen(url, timeout=60))  # noqa: S310
    for model_id in model_ids or list(registry):
        paths = model_files(model_id, registry, base)
        for item in registry[model_id]['files']:
            path = paths[item['name']]
            if (
                not force
                and path.is_file()
                and path.stat().st_size == item['size']
                and _sha256(path) == item['sha256']
            ):
                log(f'ok      {path.name}')
                continue
            fd, tmp = tempfile.mkstemp(dir=base, suffix='.part')
            try:
                with os.fdopen(fd, 'wb') as out, opener(item['url']) as response:
                    shutil.copyfileobj(response, out)
                size, digest = os.path.getsize(tmp), _sha256(tmp)
                if size != item['size'] or digest != item['sha256']:
                    raise ValueError(
                        f'{item["name"]}: downloaded {size} bytes with SHA-256 {digest}, '
                        f'expected {item["size"]} bytes with {item["sha256"]}'
                    )
                os.replace(tmp, path)
                log(f'fetched {path.name} ({size} bytes, {registry[model_id]["license"]})')
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)


def import_onnxruntime():
    """Import onnxruntime, or raise ImportError with the install hint."""
    try:
        import onnxruntime
    except ImportError as exc:
        raise ImportError(INSTALL_HINT) from exc
    return onnxruntime


def resolve_profile(name=None, profiles_doc=None):
    """``select_profile`` against the providers of the installed onnxruntime."""
    ort = import_onnxruntime()
    return select_profile(profiles_doc or load_profiles(), name, ort.get_available_providers())


def create_session(model_path, providers, threads=0):
    """Create an ONNX Runtime session on the first provider that starts.

    Returns:
        tuple: ``(session, active_providers)``.
    """
    ort = import_onnxruntime()
    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if threads:
        options.intra_op_num_threads = int(threads)
    if 'DmlExecutionProvider' in providers:
        # DirectML does not support memory patterns or parallel execution.
        options.enable_mem_pattern = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    session = ort.InferenceSession(str(model_path), sess_options=options, providers=providers)
    return session, session.get_providers()


def environment_report(profile_name=None):
    """Return text describing this machine and the profile ``auto`` (or ``profile_name``) picks."""
    lines = [
        f'python       {sys.version.split()[0]} ({platform.system()} {platform.machine()})',
        f'cpu threads  {os.cpu_count()}',
        f'models dir   {models_dir()}',
    ]
    for module in ('numpy', 'cv2'):
        try:
            imported = __import__(module)
            lines.append(f'{module:<12} {imported.__version__}')
        except ImportError:
            lines.append(f'{module:<12} missing ({INSTALL_HINT})')
    try:
        ort = import_onnxruntime()
    except ImportError as exc:
        lines.append(f'onnxruntime  missing ({exc})')
        return '\n'.join(lines)
    available = ort.get_available_providers()
    lines.append(f'onnxruntime  {ort.__version__}; providers {", ".join(available)}')
    try:
        name, profile, providers = select_profile(load_profiles(), profile_name, available)
        lines.append(
            f'profile      {name}: {", ".join(providers)}; frame_step {profile["frame_step"]}; '
            f'model {profile["contact_model"]}; jersey {profile.get("jersey_model") or "off"}'
        )
    except ValueError as exc:
        lines.append(f'profile      unavailable: {exc}')
    for model_id in load_registry():
        problems = verify_model(model_id)
        lines.append(f'model        {model_id}: {"ok" if not problems else problems[0]}')
    return '\n'.join(lines)
