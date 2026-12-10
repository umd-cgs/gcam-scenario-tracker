"""API contract tests; Google clients are replaced before any requests run."""
import io
import json
from types import SimpleNamespace
import os
import unittest
from unittest.mock import MagicMock, patch

os.environ['TRACKER_OFFLINE'] = '1'
from backend import app as api
from openpyxl import load_workbook


class APITest(unittest.TestCase):
    def setUp(self):
        api.app.config.update(TESTING=True, MAX_CONTENT_LENGTH=50 * 1024 * 1024)
        self.client = api.app.test_client()
        self.headers = {'X-Requested-With': 'GCAM-Tracker'}
        api.invalidate_cache()
        self.data = {
            'scenarios': [
                {'id': 'a', 'scenario_name': 'Same name', 'project_name': 'Research',
                 'config_file_id': 'drive-a', 'submitted': '2026-09-15T10:00:00', 'finished': '2026-09-15T12:00:00'},
                {'id': 'b', 'scenario_name': 'Same name', 'project_name': 'Research', 'config_file_id': 'drive-b'},
            ],
            'inputs': [
                {'id': '1', 'file_name': '=HYPERLINK("https://example.org")', 'folder_location': 'policy'},
                {'id': '2', 'file_name': 'shared.xml', 'folder_location': 'base'},
            ],
            'junctions': [
                {'scenario_id': 'a', 'input_file_id': '1', 'component_key': 'policy'},
                {'scenario_id': 'a', 'input_file_id': '2', 'component_key': 'base'},
                {'scenario_id': 'b', 'input_file_id': '2', 'component_key': 'base'},
            ],
        }
        self.patches = [patch.object(api, 'initialize_google', return_value=True),
                        patch.object(api, 'scenarios_sheet', MagicMock()),
                        patch.object(api, 'inputs_sheet', MagicMock()),
                        patch.object(api, 'junction_sheet', MagicMock()),
                        patch.object(api, 'file_storage_sheet', MagicMock()),
                        patch.object(api, 'zaratan_logs_sheet', MagicMock()),
                        patch.object(api, 'saved_filters_sheet', MagicMock()),
                        patch.object(api, 'read_scenario_records', side_effect=lambda: self.data['scenarios']),
                        patch.object(api, 'read_input_records', side_effect=lambda: self.data['inputs']),
                        patch.object(api, 'read_junction_records', side_effect=lambda: self.data['junctions'])]
        for patcher in self.patches:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_saved_filter_lifecycle_and_shared_label(self):
        state = {'search': 'alex', 'project': 'Research', 'status': '',
                 'columns': [{'id': 'person', 'value': ['Alex']},
                             {'id': 'description', 'value': 'climate'}],
                 'column_visibility': {'status': False, 'personal_scenario_name': True}}
        api.saved_filters_sheet.get_all_values.return_value = [
            ['id', 'tab', 'name', 'saved_by', 'filters_json', 'created_at']]
        body = {'tab': 'scenarios', 'name': ' My view ', 'saved_by': ' Sam ', 'filters': state}
        self.assertEqual(self.client.post('/api/saved-filters', json=body).status_code, 403)
        response = self.client.post('/api/saved-filters', json=body, headers=self.headers)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json['name'], 'My view')
        self.assertEqual(response.json['saved_by'], 'Sam')
        self.assertEqual(api.saved_filters_sheet.append_row.call_args.kwargs['value_input_option'], 'RAW')
        view_id = response.json['id']
        row = [view_id, 'scenarios', 'My view', 'Sam', json.dumps(state), response.json['created_at']]
        api.saved_filters_sheet.get_all_values.return_value = [
            ['id', 'tab', 'name', 'saved_by', 'filters_json', 'created_at'], row]
        listed = self.client.get('/api/saved-filters')
        self.assertEqual(listed.json['saved_filters'][0]['filters'], state)
        self.assertEqual(self.client.post('/api/saved-filters', json={**body, 'name': 'my VIEW'}, headers=self.headers).status_code, 409)
        api.saved_filters_sheet.find.return_value = SimpleNamespace(row=2)
        api.saved_filters_sheet.row_values.return_value = row
        updated = {**state, 'search': 'new'}
        response = self.client.patch(f'/api/saved-filters/{view_id}', json={'filters': updated}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['filters'], updated)
        self.assertEqual(json.loads(api.saved_filters_sheet.update_cell.call_args.args[2]), updated)
        self.assertEqual(self.client.delete(f'/api/saved-filters/{view_id}', headers=self.headers).status_code, 200)
        api.saved_filters_sheet.delete_rows.assert_called_once_with(2)

    def test_saved_filter_rejects_invalid_states(self):
        api.saved_filters_sheet.get_all_values.return_value = [
            ['id', 'tab', 'name', 'saved_by', 'filters_json', 'created_at']]
        valid = {'search': '', 'project': '', 'status': '', 'columns': [],
                 'column_visibility': {}}
        for state in [
            {**valid, 'columns': [{'id': 'actions', 'value': 'x'}]},
            {**valid, 'columns': [{'id': 'person', 'value': 'Alex'}]},
            {**valid, 'columns': [{'id': 'description', 'value': 'x'}] * 2},
            {**valid, 'search': ['wrong']},
            {**valid, 'column_visibility': {'actions': False}},
            {**valid, 'column_visibility': {'scenario_name': False}},
            {**valid, 'column_visibility': {'status': 'false'}},
        ]:
            response = self.client.post('/api/saved-filters', json={
                'tab': 'scenarios', 'name': 'Bad', 'saved_by': '', 'filters': state,
            }, headers=self.headers)
            self.assertEqual(response.status_code, 400, state)
        api.saved_filters_sheet.append_row.assert_not_called()
        api.saved_filters_sheet.find.return_value = None
        missing = self.client.delete('/api/saved-filters/unknown', headers=self.headers)
        self.assertEqual(missing.status_code, 404)

    def test_liveness_does_not_connect_to_google(self):
        response = self.client.get('/health')
        self.assertEqual(response.json, {'status': 'ok'})
        api.initialize_google.assert_not_called()

    def test_offline_returns_json_503(self):
        api.initialize_google.return_value = False
        for route in ['/api/data', '/api/health', '/api/scenarios/a']:
            response = self.client.get(route)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json['status'], 'error')

    def test_dashboard_relationships_and_cache(self):
        response = self.client.get('/api/data')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['scenarios'][0]['input_count'], 2)
        self.assertEqual(response.json['scenarios'][0]['duration'], '2h 0m')
        self.assertEqual(response.json['input_files'][1]['scenario_count'], 2)
        self.client.get('/api/data')
        self.assertEqual(api.read_scenario_records.call_count, 1)
        self.client.get('/api/data?refresh=1')
        self.assertEqual(api.read_scenario_records.call_count, 2)

    def test_newest_run_replaces_older_run_in_tracker_but_history_is_preserved(self):
        self.data['scenarios'] = [
            {'id': 'old', 'scenario_name': 'Baseline', 'person': 'Alex',
             'date_run': '2026-09-15', 'upload_date': '2026-09-15T08:00:00',
             'job_id': '100', 'finished': '2026-09-15T12:00:00'},
            {'id': 'new', 'scenario_name': ' baseline ', 'person': ' alex ',
             'date_run': '2026-09-15', 'upload_date': '2026-09-15T14:00:00',
             'job_id': '101', 'submitted': '2026-09-15T14:00:00'},
            {'id': 'other-person', 'scenario_name': 'Baseline', 'person': 'Sam',
             'date_run': '2026-09-16'},
            {'id': 'unassigned', 'scenario_name': 'Baseline', 'person': '',
             'date_run': '2026-09-17'},
        ]
        self.data['junctions'] = [
            {'scenario_id': 'old', 'input_file_id': '1', 'component_key': 'policy'},
            {'scenario_id': 'new', 'input_file_id': '2', 'component_key': 'base'},
        ]
        dashboard = self.client.get('/api/data').json
        self.assertEqual({row['id'] for row in dashboard['scenarios']},
                         {'new', 'other-person', 'unassigned'})
        current = next(row for row in dashboard['scenarios'] if row['id'] == 'new')
        self.assertEqual(current['run_count'], 2)
        self.assertEqual(current['input_count'], 1)
        self.assertEqual(dashboard['input_files'][0]['scenario_count'], 0)
        old = self.client.get('/api/scenarios/old').json
        self.assertFalse(old['scenario']['is_latest_run'])
        self.assertEqual(old['scenario']['latest_run_id'], 'new')
        self.assertEqual([run['id'] for run in old['run_history']], ['new', 'old'])
        self.assertEqual(old['input_files'][0]['id'], '1')
        self.assertEqual(self.client.get('/api/inputs/1').json['scenarios'], [])

    def test_run_order_uses_run_date_before_upload_date(self):
        self.data['scenarios'] = [
            {'id': 'old', 'scenario_name': 'Baseline', 'person': 'Alex',
             'date_run': '2026-09-15', 'upload_date': '2026-09-20'},
            {'id': 'new', 'scenario_name': 'Baseline', 'person': 'Alex',
             'date_run': '2026-09-16', 'upload_date': '2026-09-16'},
        ]
        self.assertEqual(self.client.get('/api/data').json['scenarios'][0]['id'], 'new')

    def test_failed_read_is_not_empty_success_or_partial_cache(self):
        api.read_input_records.side_effect = RuntimeError('Google unavailable')
        response = self.client.get('/api/data')
        self.assertEqual(response.status_code, 502)
        self.assertIsNone(api._cache['data'])

    def test_details_return_json_and_relationships(self):
        response = self.client.get('/api/scenarios/a')
        self.assertEqual(response.json['input_files'][0]['component_key'], 'policy')
        response = self.client.get('/api/inputs/2')
        self.assertEqual(len(response.json['scenarios']), 2)
        self.assertEqual(self.client.get('/api/scenarios/missing').status_code, 404)
        self.assertEqual(self.client.get('/api/inputs/999').status_code, 404)

    def test_browser_writes_need_verification_header(self):
        response = self.client.patch('/api/scenarios/a', json={'description': 'blocked'})
        self.assertEqual(response.status_code, 403)
        api.scenarios_sheet.batch_update.assert_not_called()

    def test_patch_validates_field_names_types_and_dates(self):
        for body in [{'id': 'replace'}, {'project_name': []}, {'submitted': 'nonsense'}, {}, []]:
            response = self.client.patch('/api/scenarios/a', json=body, headers=self.headers)
            self.assertEqual(response.status_code, 400, body)
        api.scenarios_sheet.batch_update.assert_not_called()

    def test_patch_malformed_json_remains_400(self):
        response = self.client.patch('/api/scenarios/a', data='{', content_type='application/json', headers=self.headers)
        self.assertEqual(response.status_code, 400)

    def test_patch_batches_changes_and_updates_warm_cache(self):
        self.client.get('/api/data')
        api.scenarios_sheet.col_values.return_value = ['id', 'a', 'b']
        response = self.client.patch('/api/scenarios/a', json={'description': 'Updated', 'project_name': 'New'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        updates = api.scenarios_sheet.batch_update.call_args.args[0]
        self.assertEqual(len(updates), 2)
        self.assertEqual(api.scenarios_sheet.batch_update.call_args.kwargs['value_input_option'], 'RAW')
        self.assertEqual(api._cache['data']['scenarios'][0]['description'], 'Updated')

    def test_cleared_timestamp_also_clears_duration(self):
        api.scenarios_sheet.col_values.return_value = ['id', 'a']
        api.scenarios_sheet.row_values.return_value = [''] * 13 + ['2026-09-15T10:00:00', '2026-09-15T12:00:00']
        response = self.client.patch('/api/scenarios/a', json={'finished': ''}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        updates = api.scenarios_sheet.batch_update.call_args.args[0]
        self.assertIn({'range': 'Q2', 'values': [['']]}, updates)

    def test_input_metadata_patch(self):
        api.inputs_sheet.col_values.return_value = ['id', '1']
        response = self.client.patch('/api/inputs/1', json={'policy_name': 'Policy'}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        api.inputs_sheet.batch_update.assert_called_once()

    def test_bad_xml_never_uploads_or_mutates(self):
        with patch.object(api, 'upload_file_to_drive') as drive:
            for filename, data in [('bad.txt', b'<x/>'), ('bad.xml', b'<broken'), ('bad.xml', b'<!DOCTYPE x [<!ENTITY test SYSTEM "file:///etc/passwd">]><x>&test;</x>')]:
                response = self.client.post('/api/uploads/configuration', data={'config_file': (io.BytesIO(data), filename)}, headers=self.headers)
                self.assertEqual(response.status_code, 400)
            drive.assert_not_called()
            api.scenarios_sheet.append_row.assert_not_called()

    def test_configuration_upload_returns_created_id(self):
        xml = b'<Configuration><Strings><Value name="scenarioName">New run</Value></Strings><ScenarioComponents><Value name="energy">../input/base/energy.xml</Value></ScenarioComponents></Configuration>'
        with patch.object(api, 'upload_file_to_drive', return_value='drive-new'), patch.object(api, 'link_config_inputs') as links:
            response = self.client.post('/api/uploads/configuration', data={'config_file': (io.BytesIO(xml), 'configuration.xml')}, headers=self.headers)
            self.assertEqual(response.status_code, 201)
            self.assertTrue(response.json['id'])
            self.assertEqual(api.scenarios_sheet.append_row.call_args.args[0][1], 'New run')
            links.assert_called_once()
            self.assertIsNone(api._cache['data'])

    def test_drive_failure_does_not_create_scenario(self):
        with patch.object(api, 'upload_file_to_drive', return_value=None):
            response = self.client.post('/api/uploads/configuration', data={'config_file': (io.BytesIO(b'<Configuration/>'), 'config.xml')}, headers=self.headers)
            self.assertEqual(response.status_code, 502)
            api.scenarios_sheet.append_row.assert_not_called()

    def test_input_upload_updates_metadata_and_invalidates_cache(self):
        self.client.get('/api/data')
        with patch.object(api, 'find_row_by_value', return_value=2):
            response = self.client.post('/api/uploads/input', data={'input_file': (io.BytesIO(b'<scenario><region name="USA"/></scenario>'), 'input.xml')}, headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.assertIn('Only input metadata', response.json['message'])
            api.inputs_sheet.batch_update.assert_called_once()
            self.assertIsNone(api._cache['data'])

    def test_upload_limit_json_response(self):
        api.app.config['MAX_CONTENT_LENGTH'] = 100
        response = self.client.post('/api/uploads/input', data={'input_file': (io.BytesIO(b'x' * 200), 'input.xml')}, headers=self.headers)
        self.assertEqual(response.status_code, 413)
        self.assertEqual(response.json['status'], 'error')

    def test_download_and_missing_file(self):
        with patch.object(api, 'get_file_content', return_value='<Configuration/>'):
            response = self.client.get('/api/scenarios/a/configuration')
            self.assertEqual(response.status_code, 200)
            self.assertIn('attachment;', response.headers['Content-Disposition'])
            self.assertEqual(response.data, b'<Configuration/>')
        with patch.object(api, 'get_file_content', return_value=None):
            self.assertEqual(self.client.get('/api/scenarios/a/configuration').status_code, 502)

    def test_configuration_comparison_and_export(self):
        for ids in ['', 'a', 'a,a']:
            self.assertEqual(self.client.get('/api/comparisons?ids=' + ids).status_code, 400)
            self.assertEqual(self.client.get('/api/comparisons/export?ids=' + ids).status_code, 400)
        self.assertEqual(self.client.get('/api/comparisons?ids=a,missing').status_code, 404)
        configs = {
            'drive-a': '<Configuration><ScenarioComponents><Value>input/a.xml</Value><Value>input/b.xml</Value><Value>input/other/same.xml</Value></ScenarioComponents></Configuration>',
            'drive-b': '<Configuration><ScenarioComponents><Value>input/b.xml</Value><Value>input/a.xml</Value><Value>input/base/same.xml</Value></ScenarioComponents></Configuration>',
        }
        with patch.object(api, 'get_file_content', side_effect=configs.get):
            response = self.client.get('/api/comparisons?ids=a,b')
            self.assertEqual(response.status_code, 200)
            rows = response.json['rows']
            moved = [cell for row in rows for cell in row if cell and cell['reordered']]
            self.assertEqual(len(moved), 2)
            self.assertEqual(len({cell['path'] for cell in moved}), 1)
            for index, expected in enumerate([['input/a.xml', 'input/b.xml', 'input/other/same.xml'], ['input/b.xml', 'input/a.xml', 'input/base/same.xml']]):
                self.assertEqual([row[index]['path'] for row in rows if row[index]], expected)
            for row in rows:
                for cell in row:
                    if cell:
                        self.assertEqual(cell['missing'], 'same.xml' in cell['path'])
            export = self.client.get('/api/comparisons/export?ids=a,b')
            self.assertRegex(export.headers['Content-Disposition'], r'filename="config_comp_Research_\d{6}_\d{4}\.xlsx"')
            workbook = load_workbook(io.BytesIO(export.data))
            sheet = workbook.active
            self.assertEqual([sheet.cell(1, col).value for col in (1, 2)], ['Same name (a)', 'Same name (b)'])
            for row_index, row in enumerate(rows, 2):
                for col_index, cell in enumerate(row, 1):
                    exported = sheet.cell(row_index, col_index)
                    self.assertEqual(exported.value, cell['path'] if cell else None)
                    if cell and cell['missing']:
                        self.assertEqual(exported.fill.fgColor.rgb, '00FFFF00')
                    elif cell and cell['reordered']:
                        self.assertEqual(exported.fill.fgColor.rgb, '0092D050')
                    elif cell:
                        self.assertIsNone(exported.fill.patternType)
            self.data['scenarios'][1]['project_name'] = 'Other'
            export = self.client.get('/api/comparisons/export?ids=a,b')
            self.assertRegex(export.headers['Content-Disposition'], r'filename="config_comp_\d{6}_\d{4}\.xlsx"')
            self.data['scenarios'][1]['project_name'] = ''
            export = self.client.get('/api/comparisons/export?ids=a,b')
            self.assertRegex(export.headers['Content-Disposition'], r'filename="config_comp_\d{6}_\d{4}\.xlsx"')
            self.data['scenarios'][0]['project_name'] = '../Energy / Futures'
            self.data['scenarios'][1]['project_name'] = '../energy / futures'
            export = self.client.get('/api/comparisons/export?ids=a,b')
            self.assertRegex(export.headers['Content-Disposition'], r'filename="config_comp_Energy_Futures_\d{6}_\d{4}\.xlsx"')
        with patch.object(api, 'get_file_content', return_value=None):
            self.assertEqual(self.client.get('/api/comparisons?ids=a,b').status_code, 502)
        self.data['scenarios'][0]['config_file_id'] = ''
        self.assertEqual(self.client.get('/api/comparisons?ids=a,b').status_code, 404)

    def test_deletion_preserves_shared_inputs(self):
        with patch.object(api, 'find_row_by_value', return_value=2):
            api.scenarios_sheet.row_values.return_value = ['a'] + [''] * 10
            api.junction_sheet.get_all_values.return_value = [['scenario_id', 'input_file_id', 'component_key'], ['a', '1', 'policy'], ['a', '2', 'base'], ['b', '2', 'base']]
            api.inputs_sheet.get_all_values.return_value = [['id', 'file_name'], ['1', 'unique.xml'], ['2', 'shared.xml'], ['3', 'standalone.xml']]
            response = self.client.delete('/api/scenarios/a', headers=self.headers)
            self.assertEqual(response.status_code, 200)
            api.junction_sheet.append_rows.assert_called_once_with([['b', '2', 'base']])
            api.inputs_sheet.append_rows.assert_called_once_with([['2', 'shared.xml'], ['3', 'standalone.xml']])

    def test_maintenance_disabled_and_legacy_routes_removed(self):
        for route in ['/api/admin/cleanup_orphaned_junctions', '/api/admin/add_zaratan_columns']:
            self.assertEqual(self.client.post(route, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get('/cleanup_orphaned_junctions').status_code, 404)
        self.assertEqual(self.client.get('/').status_code, 404)

    def test_ingestion_requires_configured_header_token(self):
        with patch.object(api, 'INGEST_TOKEN', ''):
            self.assertEqual(self.client.post('/ingest_logs', json=[]).status_code, 503)
        with patch.object(api, 'INGEST_TOKEN', 'test-token'):
            self.assertEqual(self.client.post('/ingest_logs?token=test-token', json=[]).status_code, 401)
            self.assertEqual(self.client.post('/ingest_logs', json=[], headers={'X-Ingest-Token': 'wrong'}).status_code, 401)
            self.assertEqual(self.client.post('/ingest_logs', json=[], headers={'X-Ingest-Token': 'test-token'}).status_code, 200)
            self.assertEqual(self.client.post('/ingest_logs', json=['invalid'], headers={'X-Ingest-Token': 'test-token'}).status_code, 400)

    def test_ingestion_deduplicates_and_keeps_existing_contract(self):
        record = {'job_id': '42', 'restart_count': 0, 'event': 'started'}
        stored = api.zaratan_log_to_row(record)
        api.zaratan_logs_sheet.get_all_values.return_value = [api.ZARATAN_LOG_COLUMNS, stored]
        with patch.object(api, 'INGEST_TOKEN', 'test-token'), patch.object(api, 'apply_scenario_upserts', return_value={'created': 0, 'updated': 0, 'scenario_ids': {}}), patch.object(api, 'apply_config_from_logs', return_value={}):
            response = self.client.post('/ingest_logs', json=[record], headers={'X-Ingest-Token': 'test-token'})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json['skipped'], 1)
            self.assertEqual(response.json['received'], 0)
            api.zaratan_logs_sheet.append_rows.assert_not_called()


if __name__ == '__main__':
    unittest.main()
