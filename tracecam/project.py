"""Versioned, self-contained project archives. No executable serialization."""
from dataclasses import asdict
from hashlib import sha256
import json
import os
from pathlib import Path
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED

from PySide6.QtCore import QByteArray, QDataStream, QIODevice
from PySide6.QtGui import QPainterPath
from shapely import from_wkb
from shapely.geometry import MultiLineString

from .core import Expose, Machine, MotionJob, Travel, validate_moves, path_exposures
from .export import upgrade_calibration_header
from .cli import parse_isolation_config
from .gerber import Copper
from .isolation import Plan

FORMAT = 'TraceCAM project'
VERSION = 2
RESULT_FIELDS = ('issues', 'blocking_issues', 'warnings', 'regions', 'ready', 'import_warnings',
                 'summary', 'samples', 'footprint_ready', 'generation_seconds', 'preview_seconds',
                 'footprint_seconds', 'artifacts', 'layer_colors', 'layer_fills', 'project_operation')


def path_bytes(path):
    data = QByteArray()
    stream = QDataStream(data, QIODevice.OpenModeFlag.WriteOnly)
    stream.setVersion(QDataStream.Version.Qt_6_0)
    stream << path
    if stream.status() != QDataStream.Status.Ok:
        raise ValueError('Could not serialize preview path')
    return bytes(data)


def read_path(data):
    stream = QDataStream(QByteArray(data))
    stream.setVersion(QDataStream.Version.Qt_6_0)
    path = QPainterPath()
    stream >> path
    if stream.status() != QDataStream.Status.Ok or not stream.atEnd():
        raise ValueError('Invalid preview path in project')
    return path


def save_project(destination, config, source_name, source_bytes, result, view, workspace=None):
    """Write beside the destination and replace only after a complete archive."""
    from .ui import MainWindow
    MainWindow.validate_config(config)
    if result and result.get('project_config', config) != config:
        raise ValueError('Settings changed since generation; regenerate before saving these paths')
    destination = Path(destination)
    descriptor, temporary = tempfile.mkstemp(prefix='.tracecam-', suffix='.tmp', dir=destination.parent)
    os.close(descriptor)
    try:
        with ZipFile(temporary, 'w', compression=ZIP_DEFLATED, compresslevel=1) as archive:
            manifest = dict(format=FORMAT, version=VERSION, config=config, source_name=Path(source_name).name,
                            source_sha256=sha256(source_bytes).hexdigest(), view=view)
            archive.writestr('source.gerber', source_bytes)
            if workspace is not None:
                workspace_meta = {k: v for k, v in workspace.items() if k != 'sources'}
                workspace_meta['sources'] = []
                for index, source in enumerate(workspace['sources']):
                    entry = f'sources/{index}.gerber'
                    archive.writestr(entry, source.data)
                    workspace_meta['sources'].append(dict(name=source.name, entry=entry,
                                                         sha256=sha256(source.data).hexdigest()))
                manifest['workspace'] = workspace_meta
            if result is not None:
                manifest['result'] = {k: result[k] for k in RESULT_FIELDS if k in result}
                manifest['layers'] = list(result['layers'])
                # Isolation and clearing reconstruct style data from saved
                # movements. Calibration has no movement snapshot in old archives.
                if result.get('exposure_preview') is not None and not (
                        result.get('clearing_snapshot') or result.get('isolation_snapshot')):
                    manifest['exposure_preview'] = True
                    archive.writestr('exposure/segments.bin', result['exposure_preview'].segments.tobytes())
                for index, path in enumerate(result['layers'].values()):
                    archive.writestr(f'layers/{index}.path', path_bytes(path))
                # Save prepared CPU mesh bytes, never context-owned GL resources.
                def mesh_data(mesh):
                    number = mesh_data.counter
                    mesh_data.counter += 1
                    entry = f'meshes/{number}.bin'
                    archive.writestr(entry, mesh.vertices)
                    return dict(entry=entry, count=mesh.count, bounds=list(map(float, mesh.bounds)),
                                lines=mesh.lines, tiles=[mesh_data(t) for t in mesh.tiles],
                                levels=[(t, mesh_data(m)) for t, m in mesh.levels])
                mesh_data.counter = 0
                manifest['meshes'] = {name: mesh_data(mesh) for name, mesh in result.get('gpu_meshes', {}).items()}
                clearing = result.get('clearing_snapshot')
                if clearing is not None:
                    manifest['clearing'] = dict(title=clearing.job.title, warnings=clearing.warnings,
                                               footprint=clearing.footprint is not None)
                    if clearing.job.travel_report is not None:
                        manifest['clearing']['travel_report'] = asdict(clearing.job.travel_report)
                    if clearing.job.heat_reports:
                        from .thermal import MODEL
                        manifest['clearing']['heat_model'] = MODEL
                        manifest['clearing']['heat_reports'] = [asdict(r) for r in clearing.job.heat_reports]
                    moves = [((['travel', m.x, m.y] if m.feed is None else ['travel', m.x, m.y, m.feed]) if isinstance(m, Travel) else
                              ['expose', m.x, m.y, m.feed, m.power]) for m in clearing.job.moves]
                    archive.writestr('clearing/moves.json', json.dumps(moves, allow_nan=False))
                    archive.writestr('clearing/openings.wkb', clearing.openings.wkb)
                    if clearing.footprint is not None:
                        archive.writestr('clearing/footprint.wkb', clearing.footprint.wkb)
                snapshot = result.get('isolation_snapshot')
                if snapshot is not None:
                    copper, plan = snapshot.copper, snapshot.plan
                    if sha256(source_bytes).hexdigest() != copper.source_hash:
                        raise ValueError('Gerber changed since generation. Regenerate before saving this result.')
                    manifest['copper'] = {name: getattr(copper, name) for name in
                        ('source_bounds', 'translation', 'object_count', 'source_hash', 'file_function', 'file_polarity', 'warnings')}
                    manifest['plan'] = {name: getattr(plan, name) for name in
                        ('issues', 'geometry_issues', 'warnings', 'contour_count')}
                    shapes = dict(copper=copper.geometry, outlines=copper.outlines, board=plan.board,
                                  plan_copper=plan.copper, inaccessible=plan.inaccessible,
                                  paths=MultiLineString(plan.paths), footprint=plan.footprint)
                    manifest['shapes'] = [name for name, shape in shapes.items() if shape is not None]
                    for name in manifest['shapes']:
                        archive.writestr(f'geometry/{name}.wkb', shapes[name].wkb)
            archive.writestr('project.json', json.dumps(manifest, allow_nan=False))
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {'project_saved': str(destination)}


def load_project(filename, gpu=False):
    """Restore calculated geometry without parsing Gerber or generating contours."""
    from .ui import MainWindow, attach_isolation_snapshot, footprint_tiles
    from .gpu import Mesh
    try:
        with ZipFile(filename) as archive:
            manifest = json.loads(archive.read('project.json'))
            if manifest.get('format') != FORMAT or manifest.get('version') not in (1, VERSION):
                raise ValueError('Unsupported TraceCAM project format/version')
            config = manifest['config']
            MainWindow.validate_config(config)
            if not isinstance(manifest.get('source_name'), str):
                raise ValueError('Invalid project source name')
            source = archive.read('source.gerber')
            if sha256(source).hexdigest() != manifest['source_sha256']:
                raise ValueError('Project Gerber checksum does not match')
            workspace = manifest.get('workspace')
            if workspace is not None:
                from .workspace import SourceLayer
                import math
                workspace = dict(workspace)
                anchor = workspace['anchor']
                if (len(anchor) != 2 or not all(type(v) in (int, float) and math.isfinite(v) for v in anchor)):
                    raise ValueError('Invalid shared Gerber origin')
                sources = []
                for meta in workspace['sources']:
                    data = archive.read(meta['entry'])
                    if sha256(data).hexdigest() != meta['sha256']:
                        raise ValueError('Project layer checksum does not match')
                    sources.append(SourceLayer.read(meta['name'], data))
                workspace['sources'] = sources
                if not sources or any(type(i) is not int or not 0 <= i < len(sources)
                                      for i in workspace['selected'].values()):
                    raise ValueError('Invalid machining source selection')
                # Preserve the former automatic boundary only when migrating an older project.
                workspace.setdefault('boundary_index', next((i for i, s in enumerate(sources)
                                                             if s.role == 'profile'), -1))
                boundary = workspace['boundary_index']
                if type(boundary) is not int or not -1 <= boundary < len(sources):
                    raise ValueError('Invalid boundary layer selection')
                for operation, values in workspace['settings'].items():
                    MainWindow.validate_config({'machine': config['machine'], operation: values})
            if 'mask' in config and config['mask'].get('interpretation', 'Auto') == 'Auto':
                from .gerber import load_copper
                artwork = load_copper(source) if source else None
                interpretation = ('Mask material' if artwork and 'Soldermask' in artwork.file_function
                                  and artwork.file_polarity.lower() != 'negative' else 'Openings')
                config = {**config, 'mask': {**config['mask'], 'interpretation': interpretation}}
            view = manifest.get('view', {})
            # Reject malformed camera data before replacing the current project.
            import math
            if (len(view.get('transform', [])) != 6 or len(view.get('center', [])) != 2
                    or not all(type(v) in (int, float) and math.isfinite(v)
                               for v in view['transform']+view['center'])
                    or view['transform'][0] <= 0 or view['transform'][3] <= 0
                    or not isinstance(view.get('visible'), dict)
                    or not all(isinstance(k, str) and type(v) is bool for k, v in view['visible'].items())):
                raise ValueError('Invalid project view state')
            order = view.get('layer_order', [])
            from .exposure import MODES, ExposurePreview
            if view.get('exposure_color_mode', 'default') not in MODES:
                raise ValueError('Invalid exposure color mode')
            if (not isinstance(order, list) or not all(isinstance(name, str) for name in order)
                    or len(set(order)) != len(order)):
                raise ValueError('Invalid project layer order')
            result = None
            if 'result' in manifest:
                result = {k: v for k, v in manifest['result'].items() if k in RESULT_FIELDS}
                result.update(project_source=source, project_config=config,
                              project_operation='isolation' if 'plan' in manifest else
                              'calibration' if 'calibration' in config else
                              'inverted' if 'mask' in config and config['mask']['interpretation'] == 'Mask material' else
                              'clearing' if 'mask' in config else 'preview')
                for required in ('artifacts', 'issues', 'regions', 'ready', 'summary'):
                    if required not in result:
                        raise ValueError('Incomplete project result')
                if (type(result['ready']) is not bool or not isinstance(result['summary'], str)
                        or not isinstance(result['artifacts'], dict)
                        or not all(isinstance(k, str) and isinstance(v, str) for k, v in result['artifacts'].items())
                        or not all(isinstance(v, str) for v in result['issues'])
                        or not all(len(r) == 4 and all(type(v) in (int, float) and math.isfinite(v) for v in r)
                                   for r in result['regions'])):
                    raise ValueError('Invalid project result metadata')
                artifacts = result['artifacts']
                if 'calibration' in config and 'calibration.gcode' in artifacts:
                    artifacts['calibration.gcode'] = upgrade_calibration_header(
                        artifacts['calibration.gcode'], Machine(**config['machine']),
                        config['calibration'].get('passes', 1))
                result['layers'] = {name: read_path(archive.read(f'layers/{index}.path'))
                                    for index, name in enumerate(manifest['layers'])}
                if manifest.get('exposure_preview'):
                    import numpy as np
                    payload = archive.read('exposure/segments.bin')
                    if len(payload) % 48:
                        raise ValueError('Invalid exposure preview data')
                    result['exposure_preview'] = ExposurePreview(np.frombuffer(payload, dtype='<f8'))
                if workspace is not None:
                    result['layer_fills'] = {f'Source {index+1}: {source.name}': not source.artwork.geometry.is_empty
                                            for index, source in enumerate(workspace['sources'])}
                def read_mesh(meta):
                    payload = archive.read(meta['entry'])
                    tiles = tuple(read_mesh(t) for t in meta['tiles'])
                    count, lines = meta['count'], meta['lines']
                    if (type(count) is not int or count < 0 or len(meta['bounds']) != 4
                            or len(payload) != (0 if tiles else count*(16 if lines else 8))
                            or (tiles and sum(t.count for t in tiles) != count)):
                        raise ValueError('Invalid preview mesh in project')
                    return Mesh(payload, count, tuple(meta['bounds']), lines,
                                tuple((t, read_mesh(m)) for t, m in meta['levels']), tiles)
                result['gpu_meshes'] = {name: read_mesh(meta) for name, meta in manifest.get('meshes', {}).items()}
                if 'plan' in manifest:
                    machine, settings = parse_isolation_config(config)
                    shapes = {name: from_wkb(archive.read(f'geometry/{name}.wkb')) for name in manifest['shapes']}
                    copper_meta = manifest['copper']
                    for name in ('source_bounds', 'translation', 'file_function', 'warnings'):
                        copper_meta[name] = tuple(copper_meta[name])
                    copper = Copper(geometry=shapes['copper'], outlines=shapes.get('outlines'), **copper_meta)
                    if copper.source_hash != manifest['source_sha256']:
                        raise ValueError('Project geometry source does not match its Gerber')
                    paths = tuple(shapes['paths'].geoms)
                    moves = []
                    for path in paths:
                        coords = list(path.coords)
                        for _ in range(settings.passes):
                            moves.append(Travel(*coords[0]))
                            moves.extend(path_exposures(coords, settings.feed, settings.power,
                                                       settings.power_x, settings.power_y, settings.feed_x, settings.feed_y))
                    job = MotionJob(machine, tuple(moves), settings.passes)
                    meta = manifest['plan']
                    issues = list(meta['issues'])
                    try:
                        validate_moves(job)
                    except ValueError as error:
                        issues.append(str(error))
                    issues = tuple(dict.fromkeys(issues))
                    plan = Plan(job, shapes['plan_copper'], shapes['board'], paths, shapes.get('footprint'),
                                shapes['inaccessible'], issues, meta['contour_count'],
                                tuple(meta['geometry_issues']), tuple(meta['warnings']))
                    result.update(ready=not issues, blocking_issues=list(issues),
                                  issues=list(issues)+['Warning: '+w for w in plan.warnings])
                    attach_isolation_snapshot(result, manifest['source_name'], copper, plan, settings,
                                              None, None, gpu)
                    if not gpu and 'Burn footprint' in result['layers'] and plan.footprint is not None:
                        result['footprint_tiles'] = footprint_tiles(plan.footprint, result['layers']['Burn footprint'])
                if 'clearing' in manifest:
                    from .ui import ClearingSnapshot, attach_clearing_snapshot
                    meta = manifest['clearing']
                    moves = []
                    for move in json.loads(archive.read('clearing/moves.json')):
                        if len(move) in (3, 4) and move[0] == 'travel':
                            moves.append(Travel(*move[1:]))
                        elif len(move) == 5 and move[0] == 'expose':
                            moves.append(Expose(*move[1:]))
                        else:
                            raise ValueError('Invalid clearing movement')
                    if meta['title'] not in ('area-clearing', 'inverted-clearing', 'mask-removal'):
                        raise ValueError('Invalid clearing operation')
                    from .thermal import HeatReport, MODEL
                    if meta.get('heat_reports') and meta.get('heat_model') != MODEL:
                        raise ValueError('Unsupported heating estimate model')
                    reports = tuple(HeatReport(**r) for r in meta.get('heat_reports', []))
                    from .routing import TravelReport
                    travel_report = TravelReport(**meta['travel_report']) if meta.get('travel_report') else None
                    job = MotionJob(Machine(**config['machine']), tuple(moves), config['mask']['passes'], meta['title'], reports, travel_report)
                    validate_moves(job)
                    openings = from_wkb(archive.read('clearing/openings.wkb'))
                    footprint = from_wkb(archive.read('clearing/footprint.wkb')) if meta['footprint'] else None
                    snapshot = ClearingSnapshot(job, openings, config, manifest['source_name'], meta['warnings'], footprint)
                    attach_clearing_snapshot(result, snapshot, gpu)
                    if not gpu and result.get('footprint_ready') and footprint is not None:
                        result['footprint_tiles'] = footprint_tiles(footprint, result['layers']['Burn footprint'])
            return dict(project_loaded=str(filename), config=config, source_bytes=source,
                        source_name=manifest['source_name'], result=result, view=view, workspace=workspace)
    except Exception as error:
        raise ValueError(f'Could not open project: {error}') from error
