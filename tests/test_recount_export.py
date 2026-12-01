import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from data.RecountExport import native_channels_preserved, render_recount
from data.RecountFile import (lua, pack_payload, parsed_recount_path, parsed_uuid, read_payload,
                              string_bytes, table_fields)
from replayer.RecountCredits import RecountCredit


class RecountExportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.source = Path(tmp.name) / "2026-12-01-15-17-46_史朝义_384.fstt.jx3dat"
        self.uuid = "简体测试"
        self.original = [self.uuid, "史朝义", 2, 1796109466, 1000, 384, 384001,
                         {42: [[1000, 1040, 0]]}, {42: "甲"}, {42: 12},
                         {"1,0,1": ["已有技能",False,1,3,1]},
                         [390,120,119,{}], [389,130,127,{}], [389,130,127,{}],
                         [390,120,119,{}], 0, [300,20,20,{}],{}, "眉间雪",835]
        self.write_source()
        self.info = SimpleNamespace(
            map="25人普通洛阳之战", player={"42": object()}, npc={"87": object()},
            getName=lambda k: "首领" if k == "87" else "甲", getOcc=lambda k: "0",
            recountMarkers=[(True,self.uuid,1796109466,1000,0,0),
                            (False,self.uuid,1796109850,385000,0,384001)])
        self.tracker = SimpleNamespace(
            rdps={"player":{"42":{"sum":2.6}}},
            rhps={"player":{"42":{"sum":-2.8}}},
            thps={"status":"available","player":{"42":{"sum":4.0}}})
        self.actor = SimpleNamespace(bld=SimpleNamespace(info=self.info), combatTracker=self.tracker)
        damage = RecountCredit("1,9,1","甲", "87", 1.3, 5, 1)
        heal = RecountCredit("2,9,1", '雪海（受疗增益）', "42", -2.8, None, None)
        self.entries = [("rdps","42",[damage, damage._replace(hit=2,result=0)]),
                        ("rhps","42",[heal]),("thps","42",[heal._replace(amount=4)])]

    def write_source(self):
        payload = b"return " + lua(self.original,"gb18030")
        self.source.write_bytes(pack_payload(payload))

    def render(self):
        with patch("replayer.RecountCredits.iter_recount_credits",return_value=self.entries):
            return render_recount(self.source,self.actor)

    def test_raw_credits_sources_native_clocks_and_unchanged_channels(self):
        before = self.source.read_bytes()
        derived = parsed_recount_path(self.source)
        derived.write_bytes(self.render())
        self.assertEqual(self.source.read_bytes(),before)
        self.assertEqual(derived.name, "2026-12-01-15-17-46_史朝义（解析）_384.fstt.jx3dat")
        source = table_fields(read_payload(self.source)[7:])
        result = table_fields(read_payload(derived)[7:])
        self.assertEqual(result[1],lua(parsed_uuid(self.uuid),"gb18030"))
        self.assertEqual(result[2],lua("史朝义（解析）","gb18030"))
        for k in (6,7,8,14,15):
            self.assertEqual(result[k],source[k])
        for key, clock, total, count in [(12,390,3,2),(13,389,-3,1),(17,389,4,1)]:
            channel = table_fields(result[key])
            self.assertEqual(int(channel[1]),clock)
            self.assertEqual(int(channel[3]),total)
            row = table_fields(table_fields(channel[4])[42])
            skill, raw = next(iter(table_fields(row[4]).items()))
            self.assertNotEqual(skill,b"1,0,1")
            self.assertEqual(int(table_fields(raw)[1]),count)
            self.assertEqual(int(table_fields(raw)[6]),total)
            self.assertEqual(table_fields(table_fields(result[11])[skill])[3],b"1")
        self.assertEqual(table_fields(result[9])[87],lua("首领","gb18030"))

    def test_unavailable_standard_thps_retains_native_absorb(self):
        self.tracker.thps = {"status":"unavailable","player":{}}
        self.assertEqual(native_channels_preserved(self.actor),("化解",))
        self.assertEqual(table_fields(self.render()[23:])[17],lua(self.original[16],"gb18030"))

    def test_missing_channel_timer_uses_native_fight_clock_and_preserves_open_absence(self):
        self.original[5] = 383.875
        self.original[7] = {42: [{1: 1796109600, 3: 0}]}
        self.original[12] = {2: 130, 3: 127, 4: {}}
        self.write_source()
        fields = table_fields(self.render()[23:])
        self.assertEqual(fields[8], lua(self.original[7], "gb18030"))
        for channel in (13, 17):
            row = table_fields(fields[channel])
            self.assertEqual(row[1], b"383.875")
            owner = table_fields(table_fields(row[4])[42])
            target = table_fields(table_fields(owner[5])[42])
            effect = next(iter(table_fields(owner[4])))
            self.assertEqual(table_fields(target[12])[effect],
                             table_fields(table_fields(table_fields(owner[4])[effect])[12])[42])

    def test_renamed_copy_and_invalid_pairing(self):
        other = self.source.with_name("备份.fstt.jx3dat")
        other.write_bytes(self.source.read_bytes())
        self.assertEqual(parsed_recount_path(other, "2026-12-01-15-17-46-自定义.jcl"),
                         parsed_recount_path(self.source))
        self.info.recountMarkers[1] = (False,"different",0,0,0,384001)
        with self.assertRaises(ValueError):
            self.render()

    def test_standard_filename_uses_internal_title_and_uuid_encoding(self):
        self.source = self.source.with_name("2026-12-01-15-17-46_手动名称_384.fstt.jx3dat")
        for encoding in ("utf8", "gb18030"):
            with self.subTest(encoding=encoding):
                self.source.write_bytes(pack_payload(b"return " + lua(self.original, encoding)))
                dest = parsed_recount_path(self.source, uuid=self.uuid)
                self.assertEqual(dest.name, "2026-12-01-15-17-46_史朝义（解析）_384.fstt.jx3dat")
                dest.write_bytes(self.render())
                result = table_fields(read_payload(dest)[7:])
                self.assertEqual(result[1], lua(parsed_uuid(self.uuid), encoding))
                self.assertEqual(result[2], lua("史朝义（解析）", encoding))
                with self.assertRaises(ValueError):
                    parsed_recount_path(dest)

    def test_bytes_roundtrip_and_literal_only(self):
        # A double-byte trail can be an ASCII backslash. Lua sees the bytes before the game decodes Chinese.
        value = bytes.fromhex("815c").decode("gb18030") + '"\\\n'
        self.assertEqual(string_bytes(lua(value,"gb18030")).decode("gb18030"),value)
        for bad in (b'{["s"]=unknown()}',b'{os.exit()}',b'{"valid", [2]=3} extra',b'{1+2}'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                table_fields(bad)
