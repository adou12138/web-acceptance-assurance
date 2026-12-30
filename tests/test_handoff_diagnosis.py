import importlib.util
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

spec = importlib.util.spec_from_file_location('pg_diag', Path(__file__).resolve().parents[1] / 'scripts/phase_gate.py')
gate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate)


class HandoffDiagnosis(unittest.TestCase):
    def test_distinguish_stops(self):
        state = {'mode': 'gated', 'phases': {k: {'status': 'pending'} for k in gate.PHASES}}
        plan, execution = state['phases']['plan'], state['phases']['execute']
        plan['status'] = 'in_progress'
        self.assertIn('尚未登记收尾', gate._next_action(state))
        plan['status'] = 'done'
        self.assertIn('submit execute', gate._next_action(state))
        execution['status'] = 'awaiting_approval'
        self.assertIn('尚未生成交接包', gate._next_action(state))
        state['awaiting_session_for'] = 'execute'
        with TemporaryDirectory() as tmp:
            md, data = Path(tmp) / 'a.md', Path(tmp) / 'a.json'
            plan['handoff'] = {'markdown': str(md), 'json': str(data)}
            md.write_text('fixture', encoding='utf8')
            self.assertNotIn('resume execute', gate._next_action(state))
            data.write_text('{}', encoding='utf8')
            self.assertNotIn('resume execute', gate._next_action(state))

    def test_modes(self):
        for mode in ('gated', 'autonomous'):
            for phase in gate.PHASES:
                with self.subTest(mode=mode, phase=phase):
                    phases = {k: {'status': 'done'} for k in gate.PHASES}
                    phases[phase]['status'] = 'in_progress'
                    msg = gate._next_action(dict(mode=mode, phases=phases))
                    if mode == 'autonomous':
                        self.assertNotIn('checkpoint', msg)
                    if phase == 'adjudicate':
                        self.assertNotIn('submit', msg)
                    if phase == 'execute':
                        self.assertIn('采集记录', msg)

    def test_interrupted_replace_keeps_original(self):
        from unittest.mock import patch
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.json'
            path.write_text('old', encoding='utf8')
            with patch('os.replace', side_effect=OSError('interrupted')):
                with self.assertRaises(OSError):
                    gate.save(path, {'phases': {}, 'amendments': [], 'history': []})
            self.assertEqual(path.read_text(encoding='utf8'), 'old')
            self.assertEqual(list(Path(tmp).iterdir()), [path])
