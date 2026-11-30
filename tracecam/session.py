"""Automatic last-session archive, separate from manually saved projects."""
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QCheckBox, QComboBox


def session_path():
    return Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)) / 'TraceCAM' / 'last-session.tracecam'


def save_session(window, destination):
    from .project import save_project
    from .ui import DEFAULTS

    # Keep unfinished edits as text, even if they are not valid machining
    # settings yet. Validated fallback settings let the project remain readable.
    fields = {}
    for (section, key), field in window.fields.items():
        value = (field.isChecked() if isinstance(field, QCheckBox) else
                 field.currentText() if isinstance(field, QComboBox) else field.text())
        fields.setdefault(section, {})[key] = value
    configs = {}
    for operation in ('isolation', 'mask', 'calibration'):
        try:
            configs[operation] = window.config(operation)
        except ValueError:
            configs[operation] = {'machine': dict(DEFAULTS['machine']), operation: dict(DEFAULTS[operation])}
    try:
        config = window.config()
    except ValueError:
        config = configs[window.settings_section()]
        if window.operation() == 'inverted':
            config = {**config, 'mask': {**config['mask'], 'interpretation': 'Mask material'}}
    result = window.result
    if result:
        # A running job may finish after edits. Keep its original settings
        # alongside the raw edited fields stored separately in the session.
        config = result.get('project_config', config)
    sources = tuple(window.sources)
    selected = window.selected_sources.get(window.operation(), 0)
    source_name = sources[selected].name if sources else ''
    source_bytes = sources[selected].data if sources else b''
    if not sources and window.source.text().strip():
        source_name = Path(window.source.text()).name
        source_bytes = (result['project_source'] if result and 'project_source' in result
                        else Path(window.source.text()).read_bytes())
    workspace = (dict(sources=sources, anchor=window.source_anchor,
                      selected=dict(window.selected_sources), boundary_index=window.boundary_index,
                      settings={op: values[op] for op, values in configs.items()}) if sources else None)
    transform = window.view.transform()
    center = window.view.mapToScene(window.view.viewport().rect().center())
    view = dict(transform=[transform.m11(), transform.m12(), transform.m21(), transform.m22(),
                           transform.dx(), transform.dy()], center=[center.x(), center.y()],
                visible={name: check.isChecked() for name, check in window.checks.items()},
                layer_order=window.layer_stack.order(), exposure_color_mode=window.view.exposure_color_mode,
                session=dict(version=1, fields=fields, mode=window.mode.currentText(),
                             sizes=window.workspace_splitter.sizes(),
                             machine_expanded=window.machine_toggle.isChecked()))
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    save_project(destination, config, source_name, source_bytes, result, view, workspace)


def restore_session(window, source):
    from .project import load_project
    from .ui import prepare_workspace

    source = Path(source)
    if not source.exists():
        return False
    project = load_project(source, gpu=window.view.gpu_enabled)
    state = project['view'].get('session', {})
    if (state.get('version') != 1 or state.get('mode') not in
            ('Isolation', 'Area clearing', 'Inverted clearing', 'Calibration')
            or not isinstance(state.get('fields'), dict)
            or type(state.get('machine_expanded')) is not bool
            or not isinstance(state.get('sizes'), list) or len(state['sizes']) != 3
            or any(type(v) is not int or v < 0 for v in state['sizes'])):
        raise ValueError('Invalid saved session layout')
    for section, values in state['fields'].items():
        if not isinstance(values, dict):
            raise ValueError('Invalid saved session settings')
        if section in ('isolation', 'mask', 'calibration'):
            # Old sessions must not inherit the new-workspace 50% default.
            values.setdefault('overlap_percent', '')
        if section in ('isolation', 'mask'):
            for legacy in ('feed', 'power'):
                if legacy in values:
                    value = values.pop(legacy)
                    values.setdefault(legacy + '_x', value)
                    values.setdefault(legacy + '_y', value)
        for key, value in values.items():
            field = window.fields.get((section, key))
            if field is None or (type(value) is not bool if isinstance(field, QCheckBox) else not isinstance(value, str)):
                raise ValueError('Invalid saved session field')
    # Restore artwork even when settings were edited after the last generation.
    workspace = project.get('workspace')
    if project['result'] is None and workspace:
        preview_config = {'machine': project['config']['machine'], 'isolation': workspace['settings']['isolation']}
        preview = prepare_workspace(workspace['sources'], workspace['anchor'], 0, preview_config, 'preview')
        preview['project_config'] = project['config']
        project['result'] = preview
    window.workspace_splitter.setSizes(state['sizes'])
    window.restore_project(project)
    # Suppress invalidation: these are the saved edits accompanying this result.
    for section, values in state['fields'].items():
        for key, value in values.items():
            field = window.fields[section, key]
            previous = field.blockSignals(True)
            try:
                if isinstance(field, QCheckBox):
                    field.setChecked(value)
                elif isinstance(field, QComboBox):
                    field.setCurrentText(value)
                else:
                    field.setText(value)
            finally:
                field.blockSignals(previous)
    window.machine_toggle.setChecked(state['machine_expanded'])
    window.statusBar().showMessage('Previous session restored.')
    return True
