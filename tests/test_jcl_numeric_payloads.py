"""The common JCL layouts must produce the old reader's exact string-keyed dictionaries."""
import io
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from data.BattleLogData import BattleLogData
from tools.LoadData import LuaTableAnalyserToDict


class JclNumericPayloadTests(unittest.TestCase):
    def test_numeric_layouts_match_legacy_including_spelling_and_duplicate_keys(self):
        cases = (
            ("13", "{100,true,02,false,123,1,-1,false,1,200}"),
            ("13", "{100,true,02,false,123,1,-1,false,1,200,false}\r"),
            ("21", "{-2,1,0,1,2,1,false,2,{}}"),
            ("21", "{100,200,0,1,705,1,true,3,{[0]=05,[-4]=-1,[01]=true,[0]=10}}\r"),
        )
        reader = LuaTableAnalyserToDict()
        for kind, payload in cases:
            with self.subTest(kind=kind, payload=payload):
                expected = reader.analyse(payload, delta=1)
                with patch.object(reader, 'analyse', side_effect=AssertionError("expected common layout")):
                    self.assertEqual(reader.analyseJcl(kind, payload), expected)

    def test_quotes_equipment_and_unusual_result_tables_take_the_original_path(self):
        cases = (
            ("4", '{1,"队员",21,10389,18000,{{24,8,17561}}}'),
            ("21", '{1,2,0,1,"123",2,false,2,{[0]=3,[13]=2}}'),
            ("21", '{1,2,0,1,123,2,false,2,{4,[13]=2,[14]=0}}'),
            ("21", '{1,2,0,1,123,2,false,2,{[13]={1,2}}}'),
            ("13", '{1,false,2,false,3,1,4,true,1,2.0}'),
            ("13", '{1,false,2,false,3,1,4,true,1,2,}'),
            ("14", '{1,"两句,对白",2}'),
        )
        reader = LuaTableAnalyserToDict()
        for kind, payload in cases:
            with self.subTest(kind=kind, payload=payload):
                expected = reader.analyse(payload, delta=1)
                with patch.object(reader, 'analyse', wraps=reader.analyse) as legacy:
                    self.assertEqual(reader.analyseJcl(kind, payload), expected)
                    legacy.assert_called_once_with(payload, delta=1)

    def test_file_reader_retains_event_order_source_lines_progress_and_cancellation(self):
        rows = [
            "0\t10\t100\t4000\t13\t{100,false,1,false,123,1,4,true,1,200,true}",
            "",
            "0\t11\t100\t4001\t21\t{100,200,0,1,705,1,true,3,{[0]=20,[13]=10,[14]=0}}",
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "2026-01-01-00-00-00-25人普通洛阳之战(835)-史朝义(139312).jcl"
            path.write_bytes("\r\n".join(rows).encode())
            progress = Mock()
            with redirect_stdout(io.StringIO()):
                battle = BattleLogData(progress)
                battle.loadFromJcl(str(path))
            self.assertEqual([event.dataType for event in battle.log], ["Buff", "Skill"])
            self.assertEqual(battle.log[1].sourceLine, 3)
            self.assertEqual(battle.log[1].damageEff, 10)
            self.assertEqual([call.args[0]["readPercent"] for call in progress.setNotice.call_args_list],
                             [33, 66, 100])
            progress.setNotice.side_effect = InterruptedError("取消")
            with self.assertRaisesRegex(InterruptedError, "取消"), redirect_stdout(io.StringIO()):
                BattleLogData(progress).loadFromJcl(str(path))


if __name__ == '__main__':
    unittest.main()
