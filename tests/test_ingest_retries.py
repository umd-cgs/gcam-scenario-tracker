import json
import re
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import test_api
from test_api import api
from googleapiclient.errors import HttpError


class Sheet:
    def __init__(self, header):
        self.rows = [header]
        self.fail = None

    def get_all_values(self):
        return [row[:] for row in self.rows]

    def col_values(self, col):
        return [str(row[col - 1]) for row in self.rows]

    def row_values(self, row):
        return self.rows[row - 1][:]

    def get_all_records(self, **kwargs):
        return [dict(zip(self.rows[0], row)) for row in self.rows[1:]]

    def write(self, operation, action):
        failure = self.fail
        if failure and failure[0] == operation:
            self.fail = None
            if failure[1] == 'after':
                action()
            raise OSError('temporary write failure')
        action()

    def append_rows(self, rows):
        self.write('append', lambda: self.rows.extend([row[:] for row in rows]))

    def update_cell(self, row, col, value):
        operation = 'complete' if col == 3 and not str(value).startswith('pending:') else 'reserve'
        self.write(operation, lambda: self.rows[row - 1].__setitem__(col - 1, value))

    def batch_update(self, updates):
        def apply():
            for update in updates:
                letters, row = re.fullmatch(r'([A-Z]+)([0-9]+)', update['range']).groups()
                col = 0
                for letter in letters:
                    col = col * 26 + ord(letter) - 64
                self.rows[int(row) - 1][col - 1] = update['values'][0][0]
        self.write('batch', apply)


class RetryTest(unittest.TestCase):
    def setUp(self):
        test_api.APITest.setUp(self)
        self.scenarios = Sheet(['id', 'job_id', 'config_file_id', 'scenario_name', 'finished', 'date_run', 'additional_notes'])
        self.logs = Sheet(['job_id', 'restart_count', 'event'])
        self.inputs = Sheet(['id', 'file_name', 'x', 'y', 'z', 'policy_name', 'folder_location', 'description', 'additional_notes', 'uploaded_by', 'upload_date', 'file_id'])
        self.links = Sheet(['scenario_id', 'input_file_id', 'component_key'])
        self.files = Mock()
        self.files.generateIds.return_value.execute.return_value = {'ids': ['reserved-id']}
        self.created = set()
        self.lose_upload_response = False
        def create(**kwargs):
            fid = kwargs['body']['id']
            def execute():
                if fid in self.created:
                    raise HttpError(SimpleNamespace(status=409, reason='Conflict'), b'{}')
                self.created.add(fid)
                if self.lose_upload_response:
                    self.lose_upload_response = False
                    raise OSError('upload response lost')
                return {'id': fid}
            return SimpleNamespace(execute=execute)
        self.files.create.side_effect = create
        replacements = dict(INGEST_TOKEN='test-token', scenarios_sheet=self.scenarios,
                            zaratan_logs_sheet=self.logs, inputs_sheet=self.inputs,
                            junction_sheet=self.links,
                            read_input_records=lambda: self.inputs.get_all_records(),
                            read_junction_records=lambda: self.links.get_all_records(),
                            get_drive_service=lambda: SimpleNamespace(files=lambda: self.files))
        for name, value in replacements.items():
            patcher = patch.object(api, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.started = {'event': 'started', 'job_id': '123', 'restart_count': 0,
                        'scenario_name': 'example', 'config_file': 'same.xml',
                        'started_at': '2026-12-10T10:00:00Z',
                        'config_content': '<Configuration><ScenarioComponents><Value name="policy">input/a.xml</Value></ScenarioComponents></Configuration>'}

    def send(self, event=None):
        return self.client.post('/ingest_logs', json=[event or self.started], headers={'X-Ingest-Token': 'test-token'})

    def test_creation_recovers_after_raw_append(self):
        self.scenarios.fail = ('append', 'before')
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.logs.rows), 2)
        self.assertEqual(len(self.scenarios.rows), 2)
        self.assertEqual(self.scenarios.rows[1][2], 'reserved-id')

    def test_lost_scenario_append_response_does_not_duplicate(self):
        self.scenarios.fail = ('append', 'after')
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.scenarios.rows), 2)

    def test_finished_update_replays_and_late_start_preserves_it(self):
        self.assertEqual(self.send().status_code, 200)
        finished = {'event': 'finished', 'job_id': '123', 'restart_count': 0,
                    'gcam_finished_at': '2026-12-10T12:00:00Z'}
        self.scenarios.fail = ('batch', 'before')
        self.assertEqual(self.send(finished).status_code, 503)
        self.assertEqual(self.send(finished).status_code, 200)
        self.assertTrue(self.scenarios.rows[1][4])
        self.scenarios.rows[1][3] = 'edited scenario'
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(self.scenarios.rows[1][3], 'edited scenario')
        self.assertTrue(self.scenarios.rows[1][4])

    def test_final_config_write_failure_does_not_duplicate(self):
        self.scenarios.fail = ('complete', 'before')
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.scenarios.rows[1][2], 'pending:reserved-id')
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.created), 1)
        self.assertEqual(len(self.inputs.rows), 2)
        self.assertEqual(len(self.links.rows), 2)
        self.assertEqual(self.scenarios.rows[1][2], 'reserved-id')

    def test_lost_upload_response_reuses_id(self):
        self.lose_upload_response = True
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.created), 1)
        self.files.generateIds.assert_called_once()

    def test_lost_link_append_response_does_not_duplicate(self):
        self.links.fail = ('append', 'after')
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(self.send().status_code, 200)
        self.assertEqual(len(self.links.rows), 2)

    def test_lost_reservation_response_does_not_upload_until_retry(self):
        self.scenarios.fail = ('reserve', 'after')
        self.assertEqual(self.send().status_code, 503)
        self.assertEqual(len(self.created), 0)
        self.assertEqual(self.send().status_code, 200)
        self.files.generateIds.assert_called_once()

    def test_pending_config_is_not_downloadable(self):
        self.assertIsNone(api.get_file_content('pending:reserved-id'))

    def test_required_snapshot_cannot_be_acknowledged_without_content(self):
        event = dict(self.started, config_snapshot_required=True)
        del event['config_content']
        self.assertEqual(self.send(event).status_code, 503)
        event['config_content'] = self.started['config_content']
        self.assertEqual(self.send(event).status_code, 200)
        self.assertEqual(len(self.logs.rows), 2)



if __name__ == '__main__':
    unittest.main()
