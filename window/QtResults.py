"""Qt battle and personal replay views backed by completed analysis results."""
import math
import re
from collections.abc import Mapping, MutableMapping

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QDesktopServices, QIcon, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QComboBox, QDialog, QDialogButtonBox, QRadioButton,
    QCompleter, QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QSpinBox, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QTableView, QTabWidget, QVBoxLayout, QWidget,
)

from Constants import FALLBACK_ADDRESS, HEALING_GUIDE_URL, OCC_NAME_DICT, OCC_PINYIN_DICT
from data.DisplayRanks import TEAM_METRICS
from equip.EquipmentExport import forge_tooltip
from tools.Functions import format_boost_coverage
from tools.RecordQuality import get_record_quality, is_effect_warning_only, is_valid_rank
from window.QtOccupation import add_player_choice, occupation_color, occupation_icon
from tools.ResourcePath import get_icon_path
from window.QixueDisplay import format_qixue
from window.SwordHealingView import healer_name, healing_players, sword_number, sword_numbers


METRICS = {
    'rdps': 'rDPS', 'ndps': 'nDPS', 'mrdps': '主目标 rDPS', 'mndps': '主目标 nDPS',
    'rhps': 'rHPS', 'thps': 'tHPS', 'thpsCustom': '自定义 tHPS', 'hps': '面板HPS', 'ohps': 'oHPS',
}
MARGINAL_METRICS = {'innerDps': '内边际 DPS', 'outerDps': '外边际 DPS'}
SKILLS = {
    'general': '综合', 'healer': '治疗统计', 'mufeng': '沐风', 'bcqs': '冰蚕牵丝',
    'zwjt': '醉舞九天', 'sszt': '圣手织天', 'qdtr': '千蝶吐瑞', 'dc': '蝶池',
    'mxym': '迷仙引梦', 'ghzs': '蛊惑众生', 'nvwa': '女娲补天', 'qilong': '绮栊',
    'xwgd': '仙王蛊鼎', 'dx': '蝶旋', 'ymz': '阳明指', 'syz': '商阳指', 'zlyx': '钟林毓秀',
    'lcyz': '兰摧玉折', 'kxsq': '快雪时晴', 'kxsqdot': '快雪时晴持续伤害',
    'ysjf': '玉石俱焚', 'frbd': '芙蓉并蒂', 'wozhen': '握针', 'tizhen': '提针',
    'changzhen': '长针', 'bizhen': '彼针', 'lzwh': '落子无悔', 'suiyu': '碎玉',
    'qingshu': '清疏', 'qiusu': '秋肃', 'chunni': '春泥护花', 'longwu': '泷雾',
    'lszh': '灵素中和', 'bzhf': '白芷含芳', 'cshx': '赤芍寒香', 'dgsn': '当归四逆',
    'qczl': '青川濯莲', 'ygzx': '银光照雪', 'qqhh': '七情和合', 'piaohuang': '飘黄',
    'meihua': '梅花三弄', 'zhi': '徵', 'jue': '角', 'shang': '商', 'gong': '宫', 'yu': '羽',
    'zzm': '庄周梦', 'xiangyi': '相依', 'hxpy': '回雪飘摇', 'xlwl': '翔鸾舞柳',
    'sydh': '上元点鬟', 'wmhm': '王母挥袂', 'fxda': '风袖低昂', 'zxyz': '左旋右转',
    'jwfh': '九微飞花', 'tzhy': '跳珠撼玉',
}
LABELS = {
    'bodyDamage': '本体伤害', 'addDamage': '工匠伤害', 'nailCount': '碎钉刺',
    'cleaveHits': '顺劈', 'spinHits': '旋舞剪', 'pierceHits': '钻心剜骨', 'bladeHits': '千机飞刃',
    'breakHits': '碎骨击', 'shockHits': '震荡受击', 'zodiacHits': '黄道受击',
    'woundsPeak': '千疮百孔峰值', 'shockPeak': '震荡峰值', 'fragilePeak': '脆弱峰值',
    **METRICS, **MARGINAL_METRICS, 'name': '名称', 'occ': '心法', 'score': '评分', 'num': '次数', 'time': '时间',
    'sum': '总量', 'sumPerSec': '每秒', 'percent': '占比', 'HPS': 'HPS', 'numPerSec': '每秒次数',
    'delay': '平均延迟（毫秒）', 'delaySamples': '延迟样本数', 'ticks': '有效跳数', 'effRate': '有效比例',
    'efficiency': '战斗效率', 'efficiencyNonGcd': '战斗效率', 'cover': '覆盖率',
    'coverAll': '存在比例', 'stack': '平均层数', 'heal': '治疗量', 'healEff': '有效治疗',
    'damage': '伤害', 'dps': 'DPS', 'rdpsRate': 'rDPS 占比', 'shCover': '述怀覆盖',
    'skillNum': '本体次数', 'skillHPS': '本体 HPS', 'allNum': '运功次数', 'tunhai': '吞海次数',
    'anxiangNum': '暗香次数', 'anxiangNumPerSec': '暗香每秒次数', 'shuangluanNum': '双鸾次数',
    'shengxiHPS': '生息 HPS', 'hzDirectHPS': '毫针直接 HPS', 'hzPercentHPS': '毫针比例 HPS',
    'gudaoHPS': '古道 HPS', 'pingyinHPS': '平吟 HPS', 'youxiangHPS': '犹香 HPS',
    'yuehuaHPS': '月华 HPS', 'zhenliuHPS': '枕流 HPS', 'shuangluanHPS': '首跳 HPS',
    'cizhiHPS': '辞致 HPS', 'wanqingHPS': '晚晴 HPS', 'chuimeiHPS': '垂眉 HPS',
    'raidCover': '全团护盾覆盖率', 'shieldRate': '梅花三弄覆盖率', 'shieldBreak': '破盾次数',
    'shieldEligibleMs': '有效在场时间（毫秒）', 'shieldCoveredMs': '持盾时间（毫秒）', 'HanQingNum': '寒清次数',
    'xwgdNum': '吃鼎次数', 'qilongRate': '绮栊覆盖率', 'kumuHeal': '枯木治疗量',
    'PeiwuRate': '配伍比例', 'PeiwuDPS': '配伍 DPS', 'PiaohuangNum': '飘黄次数',
    'PiaohuangAllNum': '飘黄总次数', 'PiaohuangDPS': '飘黄 DPS', 'SangrouDPS': '桑柔 DPS',
    'YujianDPS': '玉简 DPS', 'ZhuangzhouDPS': '庄周梦 DPS',
    'sketch': '装备概况', 'forge': '强化', 'spirit': '根骨', 'spunk': '元气', 'strength': '力道',
    'agility': '身法', 'attack': '攻击', 'attackBase': '基础攻击', 'healBase': '基础治疗',
    'crit': '会心等级', 'critPercent': '会心', 'critpow': '会效等级', 'critpowPercent': '会效',
    'haste': '加速等级', 'hastePercent': '加速', 'overcome': '破防等级',
    'overcomePercent': '破防', 'strain': '无双等级', 'strainPercent': '无双', 'surplus': '破招',
    'phase': '阶段', 'start': '起点', 'end': '终点', 'duration': '时长', 'source': '来源',
    'player': '玩家', 'playerID': '角色', 'target': '目标', 'mechanic': '机制', 'skill': '技能',
    'kind': '类别', 'rule': '判定依据', 'reason': '原因', 'truncated': '截至记录结束',
    'content': '内容', 'evidence': '依据', 'responsibility': '判责', 'templateID': '模板编号',
    'phasePeriods': '阶段区间', 'phaseTimes': '阶段用时', 'phaseTransitions': '阶段切换',
    'phaseChanges': '阶段标记', 'mechanicEvents': '机制记录', 'mechanics': '点名记录',
    'mechanicHits': '机制受击', 'winEvidence': '通关依据', 'endEvidence': '结束依据',
    'downtimeEvidence': '无效时间依据', 'combatEndEvidence': '脱战依据', 'soulPeriods': '聚邪区间',
    'transitionPeriods': '转场区间', 'constructPeriods': '金刚出场', 'shaPeriods': '煞将区间',
    'swords': '巨剑记录', 'chains': '锁链记录', 'shouts': '喊话', 'phaseEvidence': '分段依据',
    'phaseSummary': '阶段概况', 'limitations': '统计口径', 'mechanicNote': '机制说明',
    'bossDamageDps': '本体 DPS', 'bossDamage': '本体伤害', 'mainDps': '本体 DPS',
    'mainDamage': '本体伤害', 'stingCalls': '潜渊点名', 'inkCalls': '倒悬点名',
    'surgeHits': '奔涌命中', 'fireHits': '业火命中', 'waveHits': '浊浪命中',
    'collapseHits': '崩天命中', 'fieldCalls': '力场次数', 'swordDamage': '巨剑伤害',
    'swordDamageDps': '巨剑 DPS', 'arrowCalls': '鸣镝点名', 'hammerCalls': '千钧点名',
    'swordCalls': '承剑次数', 'slashHits': '横斩命中', 'spearHits': '突刺命中',
    'nightDamageDps': '寂夜 DPS', 'fireDamageDps': '逐焰 DPS', 'lockCalls': '逐焰锁定',
    'chainHits': '横扫命中', 'ringHits': '火环命中', 'inertDamageDps': '机关 DPS',
    'chainDamageDps': '锁链 DPS', 'prisonCalls': '钉柱点名', 'constructDamage': '金刚伤害',
    'fuyanCalls': '伏焰锁定', 'remnantCalls': '残魂点名', 'bombCalls': '投弹点名',
    'soulCalls': '聚邪点名', 'bombHits': '弹爆受击', 'abyssMax': '失魂最高层', 'abyssLimit': '失魂即死层数',
    'shaDamage': '煞将伤害', 'flyingDamage': '飞兵伤害', 'swordActivations': '激活剑符',
    'fragmentPickups': '拾取碎片', 'wingCalls': '获得翅膀', 'shadowCalls': '幽影点名',
    'imbalanceHits': '消融受击', 'invasionMax': '分流最高层',
    'effectiveTime': '有效时间（毫秒）', 'effectiveTimeDps': '输出有效时间（毫秒）',
    'effectiveTimeHealer': '治疗有效时间（毫秒）', 'winReason': '通关判据', 'evidenceVersion': '证据版本',
    'judgement': '判责', 'fieldsObserved': '观察到的力场数', 'signalEnd': '技能结束',
    'fieldEnd': '力场结束', 'boundaryEnd': '边界', 'excludedMs': '扣除时长（毫秒）',
    'affectDps': '影响输出', 'affectHealer': '影响治疗', 'sourceTemplate': '来源模板',
    'P1Time': '一阶段用时（秒）', 'P2Time': '二阶段用时（秒）', 'P3Time': '三阶段用时（秒）',
    'nightDamage': '寂夜伤害', 'fireDamage': '逐焰伤害', 'chainDamage': '锁链伤害',
    'inertDamage': '机关伤害', 'value': '数值',
    'jingliDeal': '精力打击', 'nailiDeal': '耐力打击', 'jingliTaken': '精力损失', 'nailiTaken': '耐力损失',
    'jingliHeal': '精力回复', 'nailiHeal': '耐力回复', 'skill1': '百战技能一', 'skill2': '百战技能二',
    'skill3': '百战技能三', 'zhendang': '震荡层数', 'raoluan': '扰乱次数', 'daoyingDPS': '倒影伤害',
    'heiyingDPS1': '群攻黑影伤害', 'heiyingDPS2': '单体黑影伤害', 'daodunDamage': '刀盾兵伤害',
    'suolianDamage': '锁链手伤害', 'banyun1': '首次搬运用时', 'banyun2': '第二次搬运用时',
    'banyun3': '第三次搬运用时', 'shumuDPS': '树木伤害', 'btDPS': '本体 DPS', 'gzTime': '接罐次数',
    'fyTime': '扶摇次数', 'xgDPS': '小怪 DPS', 'ws2DPS': '双武士 DPS', 'ws4DPS': '四武士 DPS',
    'fx1DPS': '恐惧阶段打错', 'fx2DPS': '武士阶段打错', 'lhDPS1': '灵护一 DPS', 'lhDPS2': '灵护二 DPS',
    'mjDPS1': '魔剑一 DPS', 'mjDPS2': '魔剑二 DPS', 'wcDPS': '外场 DPS', 'fzDPS': '符咒 DPS',
    'qyDPS': '泉眼 DPS', 'numNayuan': '纳元次数', 'numPoye': '破野次数', 'mengdieDPS': '梦蝶伤害',
    'dieyuNum': '蝶雨次数', 'yztzDamage': '图腾伤害', 'binghuaDPS': '冰晶花伤害',
    'sfsDamage': '水分身伤害', 'nxzmRight': '逆心转脉正确', 'nxzmWrong': '逆心转脉失误',
    'lzDPS': '刘展 DPS', 'qwDPS': '枪卫 DPS', 'fwDPS': '斧卫 DPS', 'zjcDPS': '张景超 DPS',
    'jfDPS1': '第一轮劲风 DPS', 'jfDPS2': '第二轮劲风 DPS', 'zflDPS1': '第一轮张法雷 DPS',
    'zflDPS2': '第二轮张法雷 DPS', 'xiuxue': '金翅鸟修血伤害', 'damageTaken': '首领回蓝次数',
    'ybj': '月崩击 DPS', 'yj': '月茧 DPS', 'sdldNum': '三刀六洞次数', 'GarbageDamage': '无效目标伤害',
    'baizhan': '百战记录', 'pozhanList': '破绽记录', 'shejian': '射箭记录', 'info': '机制详情',
    'fenshenDPS': '分身 DPS', 'winRule': '通关规则', 'winEvidenceRecommendation': '判定建议',
    'winEvidenceReport': '通关证据报告', 'phps': '原始 HPS',
    'P2Time1': '二阶段首轮用时（秒）', 'P2Time2': '二阶段次轮用时（秒）',
    'P3Time1': '三阶段首轮用时（秒）', 'P3Time2': '三阶段次轮用时（秒）',
    'P3ybjTime': '月崩击用时（秒）', 'P3yjTime': '月茧用时（秒）',
    'btTime': '本体阶段用时（秒）', 'wcTime': '外场用时（秒）',
}
for _i in range(1, 4):
    LABELS.update({f'P{_i}DPS': f'P{_i} DPS', f'P{_i}Damage': f'P{_i} 伤害',
                   f'P{_i}BossDamage': f'P{_i} 本体伤害', f'P{_i}AddEffective': f'P{_i} 小怪有效伤害',
                   f'nc{_i}DPS': f'内场 {_i} DPS', f'nc{_i}Time': f'内场 {_i} 用时（秒）'})
for _i in (1, 2):
    LABELS.update({f'yr{_i}1': f'第 {_i} 次天引 · 第一轮掩日伤害', f'yr{_i}2': f'第 {_i} 次天引 · 第二轮掩日伤害',
                   f'yr{_i}group': f'第 {_i} 次天引分组', f'yr{_i}hit': f'第 {_i} 次天引命中',
                   f'yr{_i}delay': f'第 {_i} 次天引用时（毫秒）'})
for _i in range(1, 7):
    LABELS[f'Eye{_i}Damage'] = f'阿里曼之眼 {_i} 伤害'
PERCENT = {'effRate', 'efficiency', 'efficiencyNonGcd', 'cover', 'coverAll', 'shCover', 'rdpsRate',
           'raidCover', 'shieldRate', 'qilongRate', 'PeiwuRate', 'percent'}
# These healer reports store average stacks in "cover" and time with any stacks in "coverAll".
_STACK_FIELDS = {'cover': 'wholeFightStack', 'coverAll': 'buffUptime', 'stack': 'observedStack'}
SKILL_DISPLAY_FIELDS = {group: _STACK_FIELDS for group in ('qiusu', 'zzm', 'piaohuang', 'xwgd')}
SKILL_DISPLAY_FIELDS['zxyz'] = dict(_STACK_FIELDS, num='healingEvents', numPerSec='healingEventsPerSec')
LABELS.update(wholeFightStack='全程平均层数', observedStack='队员记录平均层数', buffUptime='覆盖率',
              healingEvents='治疗结算次数', healingEventsPerSec='每秒治疗结算次数')
POT_LEVELS = {0: '观察／轻微', 1: '严重', 2: '提示', 3: '补贴'}
COMMON_ROSTER = {'name', 'occ', 'rdps', 'ndps', 'hps', 'rhps', 'thps', 'thpsRank', 'thpsRankNum', 'ahps', 'chps', 'score', 'rdpsRank', 'scoreRank',
                 'rdpsRankNum', 'scoreRankNum', 'equip', 'stunTime', 'battle', 'rdpsStatus',
                 'attributeEstimated', 'equipmentEstimated', 'rhpsRank', 'rhpsRankNum', 'exp', 'experience', 'healerScore'}


def _get(obj, name, default=None):
    return obj.get(name, default) if isinstance(obj, Mapping) else getattr(obj, name, default)


def _mapping(value):
    return value if isinstance(value, Mapping) else {}


def _thps_channels(player):
    raw, credited = _mapping(player.get('rawChannels')), _mapping(player.get('channels'))
    return [{'渠道': label, '原始量': raw.get(key), '折后得分': credited.get(key)}
            for key, label in (('ordinary', '普通回血'), ('shield', '护盾吸收'),
                               ('mitigation', '减伤'), ('debt', '清除治疗吸收'), ('ziku', '自苦（负治疗）'),
                               ('zikuExpiry', '自苦（自然消失）'), ('maxHpLoss', '上限回落截血'),
                               ('directHpLoss', '直接扣血'), ('healBoost', '受疗增益'))
            if key in raw or key in credited]


class _SwordSelector(QWidget):
    def __init__(self):
        super().__init__()
        self.group = QButtonGroup(self)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        for number, label in enumerate(('查看全程', '查看剑1', '查看剑2')):
            button = QRadioButton(label)
            self.group.addButton(button, number)
            layout.addWidget(button)
        self.group.button(0).setChecked(True)

    def for_numbers(self, numbers):
        self.setVisible(bool(numbers))
        if not numbers:
            return 0
        for number in (1, 2):
            self.group.button(number).setVisible(number in numbers)
        if self.group.checkedId() and self.group.checkedId() not in numbers:
            self.group.button(0).setChecked(True)
        return self.group.checkedId()


def _text(value):
    if value is None or value == '':
        return '—'
    if isinstance(value, bool):
        return '是' if value else '否'
    if isinstance(value, float):
        return str(int(value)) if math.isfinite(value) else '—'
    return str(value)


def _format(key, value):
    if key == 'occ':
        return OCC_NAME_DICT.get(str(value), str(value))
    if isinstance(value, (list, tuple)):
        return '、'.join(_format('', item) for item in value) or '—'
    if isinstance(value, Mapping):
        return '；'.join(f'{LABELS.get(k, k)} {_format(k, v)}' for k, v in value.items()) or '—'
    if key in ('raidCover', 'shieldRate') and isinstance(value, (int, float)):
        return f'{value:.2%}'
    if key == 'buffUptime' and isinstance(value, (int, float)):
        return f'{value * 100:.2f}'.rstrip('0').rstrip('.') + '%'
    if key in PERCENT and isinstance(value, (int, float)):
        return f'{value:.0%}'
    if key in ('wholeFightStack', 'observedStack') and isinstance(value, (int, float)):
        return f'{value:.2f}'.rstrip('0').rstrip('.')
    if key.endswith('PerSec') and key != 'sumPerSec' and isinstance(value, (int, float)):
        # Cast frequencies below one per second would all round to zero.
        return f'{value:.2f}'.rstrip('0').rstrip('.')
    return _text(value)


def _clock(ms):
    sign = '−' if ms < 0 else ''
    secs = int(abs(ms)) // 1000
    return f'{sign}{secs // 60}:{secs % 60:02}'


def _label(value=''):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    return label


def _dps_guide_button():
    button = QPushButton('rDPS 与边际 DPS 说明')
    button.setToolTip('在默认浏览器中打开剑三魔盒文章')
    button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl('https://www.jx3box.com/bps/111710')))
    return button


def _healing_guide_button():
    button = QPushButton('rHPS 与 tHPS 说明')
    button.setToolTip('在默认浏览器中打开《剑网3·济世录》的指标说明')
    button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(HEALING_GUIDE_URL)))
    return button


def _padded_page():
    page = QWidget()
    layout = QVBoxLayout(page)
    layout.setContentsMargins(8, 8, 8, 8)
    return page, layout


BAR_ROLE = Qt.ItemDataRole.UserRole + 1


def _rank_color(percent):
    # Logs thresholds, with shades readable against the desktop's light background.
    for ceiling, color in ((25, '#666666'), (50, '#137310'), (75, '#005ebe'),
                           (95, '#8b27bd'), (98, '#b15100'), (100, '#aa3377'), (101, '#886600')):
        if percent < ceiling:
            return QColor(color)


def _finite_positive(value):
    return value if isinstance(value, (float, int)) and math.isfinite(value) and value > 0 else 0


def _dps_text(value, *, signed=False):
    if not isinstance(value, (float, int)) or not math.isfinite(value):
        return '—'
    return f'{value:+,.2f}' if signed else f'{value:,.2f}'


def _equipment_score(equip):
    try:
        score = int(equip.get('score') or 0)
    except (TypeError, ValueError, OverflowError):
        score = 0
    if score > 0:
        return str(score)
    return '未记录装分' if equip.get('sketch') or equip.get('raw') else '未读取'


def _team_equipment_sketch(sketch):
    fields = (field.strip() for field in (sketch or '').split('，'))
    return '，'.join(field for field in fields if field not in ('', '无套装', '0白字', '0黄字'))


class _BarDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        fraction = index.data(BAR_ROLE)
        color = index.data(Qt.ItemDataRole.ForegroundRole)
        if fraction is None and color is None:
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        selected = bool(opt.state & QStyle.StateFlag.State_Selected)
        alternate = bool(opt.features & QStyleOptionViewItem.ViewItemFeature.Alternate)
        background = QPalette.ColorRole.AlternateBase if alternate else QPalette.ColorRole.Base
        if selected:
            background = QPalette.ColorRole.Highlight
        painter.save()
        painter.fillRect(opt.rect, opt.palette.brush(background))
        if fraction:
            bar = QColor(56, 143, 127, 55)
            if index.model().occupations:
                school = occupation_color(index.model().occupations[index.row()])
                if school:
                    bar = QColor(school)
                    bar.setAlpha(42)
            rect = opt.rect.adjusted(0, 2, 0, -2)
            rect.setWidth(round(rect.width() * fraction))
            painter.fillRect(rect, bar)
        # Let the native style draw icons, text elision and the focus indicator on top.
        opt.state &= ~QStyle.StateFlag.State_Selected
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.Alternate
        opt.backgroundBrush = QBrush(Qt.BrushStyle.NoBrush)
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        painter.restore()


class _Rows(QAbstractTableModel):
    """Show text on demand, even for long mechanic histories; selection follows source row order."""
    def __init__(self, headers, rows, parent, occupations=None, bars=None, tips=None, ranks=None, header_tips=None):
        super().__init__(parent)
        self.occupations = occupations or []
        self.headers = headers
        self.rows = rows
        self.tips = tips or {}
        self.ranks = ranks or {}
        self.header_tips = header_tips or {}
        self.bars = {}
        for column, values in (bars or {}).items():
            self.set_bars(column, values)

    def set_bars(self, column, values):
        weights = [_finite_positive(v) for v in values]
        maximum = max(weights, default=0)
        self.bars[column] = [v / maximum if maximum else 0 for v in weights]

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.headers)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        cell = (index.row(), index.column())
        if role == BAR_ROLE and index.column() in self.bars:
            return self.bars[index.column()][index.row()]
        if role == Qt.ItemDataRole.ToolTipRole and cell in self.tips:
            return self.tips[cell]
        if role == Qt.ItemDataRole.ForegroundRole and cell in self.ranks:
            return QBrush(_rank_color(self.ranks[cell]))
        if index.column() == 0 and self.occupations:
            occ = self.occupations[index.row()]
            if role == Qt.ItemDataRole.DecorationRole:
                return occupation_icon(occ)
            if role == Qt.ItemDataRole.ForegroundRole:
                color = occupation_color(occ)
                return QBrush(color) if color else None
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            return _text(self.rows[index.row()][index.column()])
        return None

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.ToolTipRole:
            return self.header_tips.get(section)
        if role == Qt.ItemDataRole.DisplayRole:
            return self.headers[section] if orientation == Qt.Orientation.Horizontal else str(section + 1)
        return None


def _table():
    table = QTableView()
    table.setItemDelegate(_BarDelegate(table))
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setAlternatingRowColors(True)
    table.setWordWrap(False)
    table.setShowGrid(False)
    table.verticalHeader().setDefaultSectionSize(23)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return table


def _fill(table, headers, rows, occupations=None, **options):
    model = _Rows(headers, list(rows), table, occupations, **options)
    old = table.model()
    old_selection = table.selectionModel()
    table.setModel(model)
    if old is not None:
        old.deleteLater()
    if old_selection is not None:
        old_selection.deleteLater()
    table.horizontalHeader().setResizeContentsPrecision(30)
    table.resizeColumnsToContents()


# Skill icons used by the original specialization reports, in their display order.
SKILL_ICONS = {
    'wozhen':1519, 'tizhen':395, 'changzhen':396, 'bizhen':1518, 'lzwh':17705, 'suiyu':13441, 'longwu':16221,
    'hxpy':894, 'xlwl':897, 'sydh':913, 'wmhm':900, 'fxda':1507, 'zxyz':904,
    'meihua':7059, 'zhi':7174, 'jue':7176, 'shang':7172, 'gong':7173, 'yu':7175,
    'lszh':16025, 'bzhf':15411, 'cshx':15414, 'dgsn':15412, 'qczl':15420, 'ygzx':15400,
    'bcqs':2745, 'zwjt':2746, 'sszt':3028, 'qdtr':2748, 'dc':9567, 'mxym':7255,
    'ymz':1527, 'syz':1514, 'zlyx':404, 'lcyz':390, 'kxsq':2999, 'ysjf':411, 'frbd':398,
}


class _CardModel(QAbstractTableModel):
    def __init__(self, cards, columns, parent):
        super().__init__(parent)
        self.cards = cards
        self.columns = columns

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else (len(self.cards) + self.columns - 1) // self.columns

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.columns

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        i = index.row() * self.columns + index.column()
        if i >= len(self.cards):
            return None
        text, icon, tooltip = self.cards[i]
        return {Qt.ItemDataRole.DisplayRole:text, Qt.ItemDataRole.ToolTipRole:tooltip,
                Qt.ItemDataRole.DecorationRole:icon}.get(role)


class _SkillCards(QTableView):
    """Keep all core skills together and wrap cards to the available window width."""
    def __init__(self, cards):
        super().__init__()
        self.setModel(_CardModel(cards, 3, self))
        self.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.verticalHeader().hide()
        self.horizontalHeader().hide()
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.verticalHeader().setDefaultSectionSize(57)
        self.setIconSize(QSize(23,23))
        self.setShowGrid(False)
        self.setWordWrap(False)
        self.setStyleSheet('QTableView::item {border:1px solid #dfe8e6; padding:2px; background:#f8faf9;}')
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        model = self.model()
        cols = max(1, min(len(model.cards), 4, self.viewport().width() // 155))
        if cols != model.columns:
            model.beginResetModel()
            model.columns = cols
            model.endResetModel()


class BattleView(QWidget):
    notesChanged = Signal()
    """Browse an actor or compact snapshot. Raw combat events are never required by this widget."""
    def __init__(self, actor, parent=None, *, personal_only=False, mask=False):
        super().__init__(parent)
        self.actor = actor
        self.detail = _mapping(_get(actor, 'detail'))
        self.occ_results = _mapping(_get(actor, 'occResult'))
        self.tracker = _get(actor, 'combatTracker', {})
        self.rdps_amounts = {}
        for player in _get(self.tracker, 'rdps', {}).get('player', {}).values():
            value = player.get('dps', player.get('sumPerSec'))
            if type(value) in (int, float) and math.isfinite(value):
                self.rdps_amounts[player.get('name')] = value
        self.roster = []
        for row in _get(actor, 'statDict', ()) or ():
            if isinstance(row, Mapping):
                self.roster.append(row)
            elif isinstance(row, (tuple, list)) and len(row) >= 3:
                # Early boss tables contain direct DPS in column 3.
                legacy = dict(name=row[0], occ=row[1], ndps=row[2])
                if len(row) > 5:
                    sketch, _, forge = str(row[5]).partition('|')
                    legacy['equip'] = {'score': row[4] if row[4] != -1 else '', 'sketch': sketch, 'forge': forge}
                if len(row) > 6:
                    legacy['stunTime'] = row[6]
                for i, value in enumerate(row[7:], 1):
                    legacy[f'旧版专项 {i}'] = value
                self.roster.append(legacy)
        self.names = list(dict.fromkeys([r['name'] for r in self.roster if r.get('name')] +
                                        list(self.occ_results)))
        self.occupations = {r["name"]: r.get("occ") for r in self.roster if r.get("name")}
        self.occupations.update({name: e.get("occ") for name, e in self.occ_results.items() if e.get("occ")})
        self.names_by_id = dict(_get(actor, 'playerNames', {}) or {})
        self.marginal = _mapping(_get(self.tracker, 'marginal'))
        for pid, stats in _mapping(self.marginal.get('players')).items():
            if stats.get('name'):
                self.names_by_id[str(pid)] = stats['name']
        for name, entry in self.occ_results.items():
            overall = _get(_get(entry, 'result', {}), 'overall', {})
            if overall.get('mykey') is not None:
                self.names_by_id[str(overall['mykey'])] = name
        for metric in METRICS:
            for pid, stats in _get(self.tracker, metric, {}).get('player', {}).items():
                if stats.get('name') in self.names:
                    self.names_by_id[str(pid)] = stats['name']
        # Older results can include a healer or a marked player outside the visible roster.
        sensitive = list(self.names) + list(self.names_by_id.values())
        for pot in _get(actor, 'potList', ()) or ():
            if pot:
                sensitive.append(str(pot[0]).strip('"'))
        for entry in self.occ_results.values():
            data = _mapping(entry.get('result', entry))
            for section in ('healer', 'dps'):
                for row in _mapping(data.get(section)).get('table', ()):
                    if isinstance(row, Mapping):
                        sensitive.append(healer_name(row))
        sensitive = list(dict.fromkeys(name for name in sensitive if isinstance(name, str) and name))
        self.aliases = {name: f'队员{i:02}' for i, name in enumerate(sensitive, 1)}
        pattern = '|'.join(map(re.escape, sorted(sensitive, key=len, reverse=True)))
        self.name_pattern = re.compile(pattern) if pattern else None
        self.mask = bool(mask)
        tracker_status = _get(self.tracker, 'rdpsStatus') or _get(self.tracker, 'rdps', {}) or {}
        self.display_ranks = _mapping(_get(actor, "displayRanks"))
        self.equipment_source_notes = _mapping(_get(actor, 'equipmentSourceNotes'))
        self.status = (_get(actor, 'attributeStatus') or self.detail.get('attributeStatus')
                       or self.detail.get('rdpsStatus') or tracker_status)
        qualities = {'attributeStatus': self.status, 'rdpsStatus': tracker_status, 'statistics': self.detail}
        self.quality = get_record_quality(qualities)
        self.effects_only = is_effect_warning_only(qualities)
        self.boss = self.detail.get('boss') or _get(actor, 'bossAnalyseName', '战斗复盘')
        self.pots = _get(actor, 'potList')
        if self.pots is None:
            self.pots = []
        self.current_player = None
        self.pages = {}
        self.setWindowTitle(self.boss)
        layout = QVBoxLayout(self)
        if personal_only:
            self.equipment_issues = {}
            layout.addWidget(_label(' · '.join(filter(None, (_get(actor, 'mapDetail'), self.boss)))))
            container = QVBoxLayout()
            layout.addLayout(container)
            self.pages[0] = (container, self._personal)
            self._render_page(container, self._personal)
            return
        header = QHBoxLayout()
        title = _label(self.boss)
        title.setStyleSheet('font-size: 22px; font-weight: 600')
        header.addWidget(title)
        result = self.detail.get('win', _get(actor, 'win'))
        status_text = {0: '未确认通关', 1: '通关'}.get(result, '通关状态未知')
        if result == 1 and self.detail.get('winInferred'):
            status_text = '推定通关（本体伤害）'
        context = [self.detail.get('map') or _get(actor, 'mapDetail'), status_text, f'{len(self.roster)} 人']
        start, end = _get(actor, 'startTime'), _get(actor, 'finalTime')
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start:
            context.append('用时 ' + _clock(end - start))
        subtitle = _label('  ·  '.join(filter(None, context)))
        subtitle.setObjectName('muted')
        title.setWordWrap(False)
        header.addSpacing(8)
        header.addWidget(subtitle, 1)
        layout.addLayout(header)
        missing = _mapping(self.status.get('missingEquipmentPlayers'))
        estimated = _mapping(self.status.get('estimatedPlayers'))
        self.equipment_issues = {}
        for player_id, issue in missing.items():
            name = self.names_by_id.get(str(player_id))
            if name in self.occupations:
                self.equipment_issues[name] = (issue, player_id in estimated or str(player_id) in estimated)
        if self.equipment_issues:
            affected = len(self.equipment_issues)
            count = sum(int(is_estimated) for _, is_estimated in self.equipment_issues.values())
            summary = f'团队装备：{len(self.roster) - affected}/{len(self.roster)} 人资料齐全'
            if count:
                summary += f'，{count} 人使用估算'
            if affected > count:
                summary += f'，{affected-count} 人资料不足'
            layout.addWidget(_label(summary))
        elif not self.quality['precise']:
            warning = _label('团队装备已读取，部分装备特效尚未建模。' if self.effects_only else '本场属性或目标参数待校准。')
            layout.addWidget(warning)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        tabs = [('团队', self._team), ('战斗记录', self._mistakes), ('数值统计', self._combat),
                ('时间轴', self._timeline), ('个人复盘', self._personal)]
        if self.detail.get('dongfang'):
            from window.QtDongfang import DongfangView
            tabs.insert(1, ('首领机制', lambda body: body.addWidget(DongfangView(self))))
        for name, factory in tabs:
            page, body = _padded_page()
            body.setContentsMargins(0, 0, 0, 0)
            self.pages[self.tabs.addTab(page, name)] = (body, factory)
        self.tabs.currentChanged.connect(self._show_tab)
        self._show_tab(0)

    def _show_tab(self, index):
        container, factory = self.pages[index]
        if not container.count():
            self._render_page(container, factory)
        if self.tabs.tabText(index) == '个人复盘':
            self.refresh_links()

    @staticmethod
    def _render_page(container, factory):
        if container.count():
            previous = container.takeAt(0).widget()
            previous.setParent(None)
            previous.deleteLater()
        page, body = _padded_page()
        container.addWidget(page)
        factory(body)

    def set_name_mask(self, mask):
        """Redraw visited pages from the same report, keeping names as selection keys."""
        if self.mask == bool(mask):
            return
        self.mask = bool(mask)
        player = self.current_player
        team_row = self.team_table.currentIndex().row() if hasattr(self, 'team_table') else -1
        pot_row = self.pot_table.currentIndex().row() if hasattr(self, 'pot_table') else -1
        metric = self.combat_selector.currentData() if hasattr(self, 'combat_selector') else None
        for container, factory in self.pages.values():
            if container.count():
                self._render_page(container, factory)
        if team_row >= 0:
            self.team_table.selectRow(team_row)
        if pot_row >= 0:
            self.pot_table.selectRow(pot_row)
        if metric:
            self.combat_selector.setCurrentIndex(self.combat_selector.findData(metric))
        if player:
            self.player_selector.setCurrentIndex(self.player_selector.findData(player))

    def _redact(self, value):
        if self.mask and self.name_pattern and isinstance(value, str):
            return self.name_pattern.sub(lambda m: self.aliases[m[0]], value)
        return value

    def _render(self, key, value):
        if key == 'name' and isinstance(value, str):
            value = LABELS.get(value, value)
        if key in ('player', 'playerID', 'target') and value is not None and not isinstance(value, (list, dict)):
            if key == 'playerID' and self.mask and str(value) not in self.names_by_id and value not in self.aliases:
                return '未识别队员'
            value = self.names_by_id.get(str(value), value)
        return self._redact(_format(key, value))

    def _team(self, body):
        extra = []
        for row in self.roster:
            for key in (*_mapping(row.get('battle')), *row):
                if key not in COMMON_ROSTER and key not in extra:
                    extra.append(key)
        measured = {metric: {player.get('name'): player.get(field, player.get('sumPerSec'))
                             for player in _mapping(_get(self.tracker, metric)).get('player', {}).values()}
                    for metric, field in (('ndps', 'dps'), ('rhps', 'hps'), ('thps', 'hps'))}
        self.team_roster = sorted(self.roster, key=lambda r: _finite_positive(self._source_rdps(r)), reverse=True)
        rows = []
        tips, ranks = {}, {}
        for i, row in enumerate(self.team_roster):
            equip = _mapping(row.get('equip'))
            rank, rank_display, tip = self._player_rank(row.get('name'))
            for col, metric in enumerate(TEAM_METRICS, 2):
                tips[i, col] = self._logs_rank(row.get('name'), metric)[2]
            if self.mask and row.get('name'):
                tips[i, 0] = row['name']
            tips[i, 6] = tip
            if source := self.equipment_source_notes.get(row.get('name')):
                tips[i, 7] = tips[i, 8] = self._redact(source)
            tips[i, 9] = forge_tooltip(equip.get('forge') or '')
            if rank is not None:
                ranks[i, 6] = rank
            rows.append([
                self._redact(row.get('name', '')) + (' *' if row.get('equipmentEstimated') else ''),
                _format('occ', row.get('occ')), self._team_rdps(row),
                *(measured[metric].get(row.get('name'), row.get(metric)) for metric in TEAM_METRICS[1:]),
                rank_display, _equipment_score(equip), _team_equipment_sketch(equip.get('sketch')),
                equip.get('forge'), row.get('stunTime'),
                *(self._render(k, row.get(k, _mapping(row.get('battle')).get(k))) for k in extra)])
        self.team_table = _table()
        _fill(self.team_table, ['玩家', '心法', *(METRICS[metric] for metric in TEAM_METRICS), '心法百分位', '装分', '装备', '强化', '被控（秒）',
                                *(LABELS.get(k, k) for k in extra)], rows, [row.get('occ') for row in self.team_roster],
              bars={0: [r[2] for r in rows]}, tips=tips, ranks=ranks,
              header_tips={0: '条形长度按本场玩家 rDPS 最高值折算', 4: '按承伤致死窗口分摊的团队治疗贡献', 5: '首领和难度的标准参数下的个人轴疗 HPS',
                           6: '同版本、同难度、同首领、同心法的百分位。治疗取标准 tHPS，输出及坦克取 rDPS。',
                           9: forge_tooltip()})
        self.team_table.setColumnWidth(0, max(145, self.team_table.columnWidth(0)))
        phases = self.detail.get('phaseTimes')
        if isinstance(phases, Mapping) and phases:
            times = '   ·   '.join(f'{phase} {_clock(seconds * 1000)}' for phase, seconds in phases.items()
                                 if isinstance(seconds, (float, int)) and seconds > 0)
            if times:
                body.addWidget(_label('阶段用时   ' + self._redact(times)))
        elif isinstance(self.detail.get('phaseSummary'), str) and self.detail['phaseSummary']:
            body.addWidget(_label(self._redact(self.detail['phaseSummary'])))
        body.addWidget(self.team_table)
        open_button = QPushButton('查看选中玩家的复盘')
        open_button.setEnabled(False)
        bar = QHBoxLayout()
        bar.addWidget(_dps_guide_button())
        bar.addStretch()
        bar.addWidget(open_button)
        body.addLayout(bar)
        def selected():
            i = self.team_table.currentIndex().row()
            return self.team_roster[i].get('name') if i >= 0 else None
        self.team_table.selectionModel().currentRowChanged.connect(
            lambda *_: open_button.setEnabled(selected() in self.occ_results))
        open_button.clicked.connect(lambda: self.open_player(selected()))
        self.team_table.clicked.connect(
            lambda index: self.open_player(self.team_roster[index.row()].get('name')) if index.column() == 0 else None)
        self.team_table.doubleClicked.connect(lambda index: self.open_player(self.team_roster[index.row()].get('name')))
        if rows:
            self.team_table.selectRow(0)

    def _source_rdps(self, row):
        name = row.get('name')
        if name in self.rdps_amounts:
            return self.rdps_amounts[name]
        value = row.get('rdps')
        if value is None:
            entry = _mapping(self.occ_results.get(name))
            skills = _mapping(entry.get('result', entry)).get('skill')
            value = _mapping(_mapping(skills).get('general')).get('rdps')
        return value if type(value) in (int, float) and math.isfinite(value) else None

    def _team_rdps(self, row):
        # An equipment estimate can replace missing player attributes only.
        # Without any target profile the tracker credits every hit to its owner.
        if self.quality.get('targetProfileUnavailable'):
            return None
        supported = self.quality['precise'] and row.get('rdpsStatus') not in ('incomplete', 'estimated')
        reference = (self.quality['estimated'] or row.get('attributeEstimated')
                     or row.get('rdpsStatus') == 'estimated' or self.effects_only)
        if supported or reference or self._rdps_rank(row.get('name'))[0] is not None:
            return self._source_rdps(row)
        return None

    def _player_rank(self, name):
        metric = 'thps' if str(self.occupations.get(name, '')).rstrip('w').endswith('h') else 'rdps'
        return self._logs_rank(name, metric)

    def _rdps_rank(self, name):
        return self._logs_rank(name, 'rdps')

    def _metric_comparison(self, name, metric):
        player = _mapping(self.display_ranks.get(name))
        # Older saved replays and individual online replies carry a single comparison.
        return player if player.get('metric') == metric else _mapping(player.get(metric))

    def _logs_rank(self, name, metric):
        title = '标准 tHPS' if metric == 'thps' else METRICS[metric]
        if metric in ('rdps', 'mrdps') and self.quality.get('targetProfileUnavailable'):
            return None, '无法归因', '本场缺少受击目标的防御数据，无法结算伤害增益。'
        display = self._metric_comparison(name, metric)
        rank, count = display.get('percent'), display.get('num')
        if display.get('scope') == 'logs' and display.get('metric') == metric:
            if metric == 'rdps' and display.get('basis') == 'unavailable':
                return None, '无法归因', '本场该玩家的 rDPS 缺少可核验的归因数据。'
            if metric == 'rhps' and display.get('basis') == 'absorb_only':
                return None, '承伤记录不完整', '本场仅还原了治疗吸收，rHPS 无法与线上完整承伤样本比较。'
            if is_valid_rank(rank) and rank <= 100 and isinstance(count, int) and count > 0:
                tip = f'线上 Logs · 同版本、同难度、同首领、同心法\n全程{title} 第 {rank:.0f} 百分位，样本 {count} 人'
                quality = {'estimated_equipment': '装备属性含估算', 'unmodeled_effects': '含未建模特效',
                           'partial_attribution': '部分归因', 'reported': '按记录值计算'}.get(display.get('basis'))
                if quality:
                    tip += '\n' + quality
                return rank, f'{rank:.0f}%', tip
        return None, '暂无线上样本', f'{title} 暂无可比较的线上百分位。需要本场实测值与同版本、同难度、同首领、同心法的对应分布。'

    def _segment_tip(self, name, part, metric):
        from tools.HealingSegments import segment_label
        mapping = _mapping(_get(self.actor, 'segmentRanks')).get(name, {})
        if not mapping.get(part, {}).get(metric):
            report = self.occ_results.get(name, {})
            mapping = (report.get('rank') or report.get('result', {}).get('rank') or {}).get('segments', {})
        row = mapping.get(part, {}).get(metric, {})
        value, count = row.get('percent'), row.get('num')
        title = f'{segment_label(part)} · {METRICS[metric]}'
        if is_valid_rank(value) and value <= 100 and isinstance(count,int) and count > 0:
            return f'{title} 第 {value:.0f} 百分位，样本 {count} 人\n同版本、同难度、同首领、同心法、同区间和计算版本'
        return f'{title} 暂无同口径线上样本。'

    def refresh_display_ranks(self, mapping):
        """Apply a new Logs distribution in place without disturbing navigation."""
        self.display_ranks = _mapping(mapping)
        if hasattr(self, 'team_table'):
            model = self.team_table.model()
            for i, row in enumerate(self.team_roster):
                for col, metric in enumerate(TEAM_METRICS, 2):
                    model.tips[i, col] = self._logs_rank(row.get('name'), metric)[2]
                rank, label, tip = self._player_rank(row.get('name'))
                model.rows[i][6], model.tips[i, 6] = label, tip
                if rank is None:
                    model.ranks.pop((i, 6), None)
                else:
                    model.ranks[i, 6] = rank
                model.rows[i][2] = self._team_rdps(row)
            if model.rowCount():
                model.set_bars(0, (row[2] for row in model.rows))
                model.dataChanged.emit(model.index(0, 0), model.index(model.rowCount()-1, 6))
        if self.current_player and getattr(self, 'personal_rank', None):
            bar = self.personal_scroll.verticalScrollBar()
            position = bar.value()
            self._change_player()
            bar.setValue(position)
        if hasattr(self,'combat_selector'):
            self.combat_selector.currentIndexChanged.emit(self.combat_selector.currentIndex())

    def _mistakes(self, body):
        if self.detail.get('dongfang'):
            body.addWidget(_label('犯错统计　碎钉刺每轮每人一条提示。选中可查看分摊前后每一口治疗，是否应奶掉由团队分工决定。'))
        self.pot_table = _table()
        self.pot_details = QPlainTextEdit()
        self.pot_details.setReadOnly(True)
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.pot_table)
        split.addWidget(self.pot_details)
        split.setStretchFactor(0, 3)
        body.addWidget(split)
        bar = QHBoxLayout()
        add = QPushButton('添加手动记录')
        add.setEnabled(bool(self.names))
        add.clicked.connect(self._manual_dialog)
        bar.addWidget(add)
        bar.addStretch()
        self.pot_actions = []
        for title, fn in [('扣 1 分', lambda: self.adjust_pot(-1)), ('加 1 分', lambda: self.adjust_pot(1)),
                          ('复制记录', self.copy_pot)]:
            button = QPushButton(title)
            button.clicked.connect(fn)
            bar.addWidget(button)
            self.pot_actions.append(button)
        body.addLayout(bar)
        QShortcut(QKeySequence.StandardKey.Copy, self.pot_table, activated=self.copy_pot)
        self._refresh_pots(0)

    def _refresh_pots(self, selection):
        rows = []
        for pot in self.pots:
            rows.append([self._redact(str(pot[0]).strip('"')), _format('occ', pot[1]),
                         POT_LEVELS.get(pot[2], pot[2]), self._redact(pot[4]), pot[6] if len(pot) > 6 else 0])
        _fill(self.pot_table, ['玩家', '心法', '性质', '记录', '分数'], rows, [p[1] for p in self.pots])
        def select():
            index = self.pot_table.currentIndex().row()
            for button in self.pot_actions:
                button.setEnabled(index >= 0)
            if index < 0:
                self.pot_details.clear()
                return
            pot = self.pots[index]
            detail = pot[5] if len(pot) > 5 else []
            lines = detail if isinstance(detail, (list, tuple)) else [detail]
            self.pot_details.setPlainText(self._redact('\n'.join(str(v) for v in [pot[4], *lines] if v)))
        self.pot_table.selectionModel().currentRowChanged.connect(select)
        if rows:
            self.pot_table.selectRow(min(max(selection, 0), len(rows)-1))
        select()

    def adjust_pot(self, delta):
        index = self.pot_table.currentIndex().row()
        if index >= 0:
            pot = list(self.pots[index])
            while len(pot) < 7:
                pot.append(0)
            pot[6] = int(pot[6]) + delta
            self.pots[index] = pot
            self._refresh_pots(index)
            self.notesChanged.emit()

    def copy_pot(self):
        index = self.pot_table.currentIndex().row()
        if index >= 0:
            pot = self.pots[index]
            name = str(pot[0]).strip('"')
            QApplication.clipboard().setText(self._redact(f'[{name}] {pot[4]}'))

    def add_pot(self, name, description, severity=0, score=0):
        if name not in self.names or not description.strip():
            return False
        occ = next((r.get('occ', '0') for r in self.roster if r.get('name') == name), '0')
        self.pots.append([name, occ, severity, self.boss, '[手动] ' + description.strip(), [], score])
        if _get(self.actor, 'potList') is None:
            if isinstance(self.actor, MutableMapping):
                self.actor['potList'] = self.pots
            elif not isinstance(self.actor, Mapping):
                self.actor.potList = self.pots
        self.notesChanged.emit()
        if hasattr(self, 'pot_table'):
            self._refresh_pots(len(self.pots)-1)
        return True

    def _manual_dialog(self):
        dialog = QDialog(self)
        dialog.setWindowTitle('添加战斗记录')
        form = QFormLayout(dialog)
        player = QComboBox()
        for name in self.names:
            add_player_choice(player, self._redact(name), name, self.occupations.get(name))
        level = QComboBox()
        for severity in (0, 1, 3):
            level.addItem(POT_LEVELS[severity], severity)
        desc = QLineEdit()
        score = QSpinBox()
        score.setRange(-999, 999)
        for label, field in [('玩家', player), ('性质', level), ('说明', desc), ('分数', score)]:
            form.addRow(label, field)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        desc.textChanged.connect(lambda text: buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(bool(text.strip())))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.add_pot(player.currentData(), desc.text(), level.currentData(), score.value())

    def _combat(self, body):
        self.combat_selector = QComboBox()
        for key, name in {**METRICS, **MARGINAL_METRICS}.items():
            if key in ('thps', 'thpsCustom') and not _get(self.tracker, key):
                continue
            self.combat_selector.addItem(name, key)
        metric_bar = QHBoxLayout()
        metric_bar.addWidget(_label('统计口径'))
        metric_bar.addWidget(self.combat_selector)
        self.combat_swords = _SwordSelector()
        metric_bar.addWidget(self.combat_swords)
        self.marginal_order = QComboBox()
        self.marginal_order.addItem('边际从低到高', False)
        self.marginal_order.addItem('边际从高到低', True)
        metric_bar.addWidget(self.marginal_order)
        self.combat_detail_for = _label()
        metric_bar.addSpacing(12)
        metric_bar.addWidget(self.combat_detail_for, 1)
        self.interval_button = QPushButton('区间内边际')
        self.interval_button.setEnabled(bool(self.marginal.get('timeline')))
        self.interval_button.clicked.connect(self._open_marginal_interval)
        metric_bar.addWidget(self.interval_button)
        self.healing_interval_button = QPushButton('区间治疗统计')
        interval_data = _get(self.tracker, 'healingIntervals')
        self.healing_interval_button.setEnabled(bool(interval_data))
        if interval_data:
            from window.QtHealingInterval import show_interval
            self.healing_interval_button.clicked.connect(lambda: show_interval(self, interval_data, self.detail))
        else:
            self.healing_interval_button.setToolTip('请用原始 JCL 重新解析以生成区间治疗统计')
        metric_bar.addWidget(self.healing_interval_button)
        guide_button = _dps_guide_button()
        metric_bar.addWidget(guide_button)
        healing_guide = _healing_guide_button()
        metric_bar.addWidget(healing_guide)
        body.addLayout(metric_bar)
        self.marginal_options = QWidget()
        options = QHBoxLayout(self.marginal_options)
        options.setContentsMargins(0, 0, 0, 0)
        options.addWidget(_label('参考候补'))
        self.candidate_selector = QComboBox()
        self.benchmark_model = self.marginal.get('benchmarkModel')
        default_candidate = {
            'active_dps_role_mean': '参战输出均值', 'dps_role_mean': '旧版·输出心法人均（含零输出）',
        }.get(self.benchmark_model, '旧版·团均纯输出')
        self.candidate_selector.addItem(default_candidate, None)
        self.candidate_selector.setToolTip(
            '候补沿用输出心法的可复制伤害和受到的增益，排除对队友的团辅、公用触发和反弹。')
        people = _mapping(self.marginal.get('players'))
        for pid in self.marginal.get('templatePlayers', ()):
            candidate = people.get(pid, {})
            if candidate.get('templateDps') is not None and isinstance(candidate.get('templateLossDps'), Mapping):
                self.candidate_selector.addItem(
                    f"{self._redact(candidate.get('name', '未识别队员'))} · {_format('occ', candidate.get('occ'))}", pid)
        options.addWidget(self.candidate_selector)
        options.addStretch()
        body.addWidget(self.marginal_options)
        self.marginal_note = _label()
        body.addWidget(self.marginal_note)
        self.combat_table, self.combat_skill, self.combat_targets = _table(), _table(), _table()
        split = QSplitter(Qt.Orientation.Vertical)
        split.setChildrenCollapsible(False)
        details = QSplitter(Qt.Orientation.Horizontal)
        details.setChildrenCollapsible(False)
        for title, table in [('团队数值', self.combat_table), ('技能明细', self.combat_skill),
                             ('目标 / 增益来源', self.combat_targets)]:
            panel, content = _padded_page()
            content.setContentsMargins(0, 0, 0, 0)
            heading = _label(title)
            heading.setStyleSheet('font-weight: 600')
            if table is self.combat_skill:
                self.combat_skill_title = heading
            if table is self.combat_targets:
                self.combat_targets_title = heading
            content.addWidget(heading)
            content.addWidget(table, 1)
            (split if table is self.combat_table else details).addWidget(panel)
            table.horizontalHeader().setStretchLastSection(False)
            table.setMinimumHeight(84)
        split.addWidget(details)
        split.setSizes([360, 240])
        details.setSizes([465, 465])
        body.addWidget(split, 1)
        def change():
            key = self.combat_selector.currentData()
            selected_name = getattr(self, '_selected_combat_name', None) if self.boss == '田承嗣' else None
            is_marginal = key in MARGINAL_METRICS
            is_axis = key in ('thps', 'thpsCustom')
            data = _get(self.tracker, key, {}) or {}
            is_healing = is_axis or key == 'rhps'
            candidates = healing_players(data) if is_healing else _mapping(data.get('player'))
            available = sword_numbers(candidates.values()) if is_healing and self.boss == '田承嗣' else set()
            sword = self.combat_swords.for_numbers(available)
            self.healing_interval_button.setVisible(key in ('rhps', 'thps', 'thpsCustom', 'hps', 'ohps'))
            guide_button.setVisible(is_marginal or key in ('rdps', 'mrdps'))
            healing_guide.setVisible(is_healing)
            self.marginal_order.setVisible(is_marginal)
            self.interval_button.setVisible(is_marginal)
            self.marginal_options.setVisible(key == 'outerDps' and bool(people))
            self.marginal_note.setVisible(is_marginal or is_axis or key == 'hps')
            self.combat_skill_title.setText('个人构成' if is_marginal else '技能明细')
            self.combat_targets_title.setText('治疗渠道' if is_axis else '团辅受益明细' if is_marginal else '目标 / 增益来源')
            if is_marginal:
                self._show_marginal(key)
                return
            if key == 'rhps' and data.get('healthCoverage') == 'absorbOnly':
                self.marginal_note.show()
                self.marginal_note.setText('缺少绝对气血上限，本场 rHPS 仅能计算已核实的治疗吸收结算。')
            if key == 'hps':
                if data.get('source') == 'panel':
                    self.marginal_note.setText('有效治疗与默认计时来自同场茗伊战斗统计。')
                elif data.get('modelRevision'):
                    self.marginal_note.setText('按 JCL 还原茗伊默认面板。未记录的离线、退组和客户端过滤可能造成差异。')
                else:
                    self.marginal_note.setText('历史复盘保存的 HPS。重新解析原始 JCL 可查看面板口径。')
            if is_axis:
                if data.get('status') == 'available':
                    title = ('自定义 tHPS（仅展示）' if key == 'thpsCustom' else
                             '标准 tHPS（分段展示）' if sword else '标准 tHPS（排名）')
                    self.marginal_note.setText(
                        f"{title} · 时间半衰期 {data['halfLifeSeconds']:g} 秒 · 份额 {data['share']:g}")
                else:
                    self.marginal_note.setText('该首领与难度尚未配置轴疗 HPS 的半衰期。')
            def amount_for(player):
                if key == 'rdps':
                    return self.rdps_amounts.get(player.get('name'))
                return player.get('sumPerSec', player.get('hps', player.get('dps')))
            def duration_for(player):
                duration = data.get('effectiveTime') if is_axis and not sword else player.get('adjustedTime', player.get('effectiveTime'))
                return _clock(duration) if isinstance(duration, (int, float)) else None
            def sort_amount(player):
                value = amount_for(player)
                return value if isinstance(value, (int, float)) and math.isfinite(value) else -math.inf
            players = [p for p in candidates.values() if not is_healing or sword_number(p) == sword]
            players.sort(key=sort_amount, reverse=True)
            blocked = key in ('rdps', 'mrdps') and not self.quality['precise'] and not (
                self.quality['estimated'] or self.effects_only)
            if key in ('rdps', 'mrdps') and self.quality.get('targetProfileUnavailable'):
                players = []
            elif blocked:
                players = [p for p in players if key == 'rdps' and self._rdps_rank(p.get('name'))[0] is not None]
            amount = [amount_for(p) for p in players]
            _fill(self.combat_table, ['玩家', '心法', METRICS[key], '总量', '有效时间'],
                  ([self._redact(healer_name(p) if sword else p.get('name')), _format('occ', p.get('occ')),
                    value, p.get('sum'), duration_for(p)]
                   for p, value in zip(players, amount)),
                  [p.get('occ') for p in players],
                  bars={0: amount},
                  tips={(i,2): (self._segment_tip(healer_name(p), f'Sword{sword}', key) if sword
                                else self._logs_rank(p.get('name'),key)[2])
                        for i,p in enumerate(players) if key in TEAM_METRICS})
            self.combat_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
            def select():
                i = self.combat_table.currentIndex().row()
                data = players[i] if i >= 0 else {}
                detail = healer_name(data) if sword else data.get('name', '')
                self._selected_combat_name = detail if is_healing else None
                if data.get('swordTarget') is not None:
                    target = self.names_by_id.get(str(data['swordTarget']), '未知队员')
                    detail += f' · 承剑者 {target}'
                    start, end = data.get('startTime'), data.get('endTime')
                    pull = _get(self.actor, 'startTime')
                    if all(isinstance(t, (int, float)) for t in (pull, start, end)):
                        detail += f' · {_clock(start - pull)}–{_clock(end - pull)}'
                    if data.get('swordStartEvidence') == 'pressure':
                        detail += ' · 起点按首次压剑受伤推定'
                self.combat_detail_for.setText(self._redact(detail))
                color = occupation_color(data.get('occ'))
                self.combat_detail_for.setStyleSheet('font-weight:600; color:' + color.name() if color else '')
                if is_axis:
                    rows = _thps_channels(data)
                    _fill(self.combat_targets, ['渠道', '原始量', '折后得分'],
                          ((row['渠道'], row['原始量'], row['折后得分']) for row in rows),
                          bars={0: [row['折后得分'] for row in rows]})
                fields = [(self.combat_skill, 'namedSkill')]
                if not is_axis:
                    fields.append((self.combat_targets, 'namedSource' if key in ('rdps', 'mrdps') else 'namedTarget'))
                for table, field in fields:
                    items = sorted(_mapping(data.get(field)).items(), key=lambda item: item[1].get('sum', 0), reverse=True)
                    amounts = [v.get('sum') for _, v in items]
                    titles = [{'namedSource':'增益来源', 'namedSkill':'技能', 'namedTarget':'目标'}[field], '次数', '总量', '占比']
                    rows = [[self._redact(name), v.get('num'), v.get('sum') if v.get('sum') != -1 else None,
                             _format('percent', v.get('percent'))] for name, v in items]
                    tips = {}
                    if field == 'namedSource':
                        titles.append('覆盖率 / 平均层数')
                        tips = {3: '相对自身伤害的比例', 4: '全程平均不超过 1 层时显示增益生效的时间占比，超过 1 层时显示全程平均层数。'}
                        for row, (_, item) in zip(rows, items):
                            row.append(format_boost_coverage(item.get('cover'), item.get('uptime')))
                    _fill(table, titles, rows,
                          [self.occupations.get(name) for name, _ in items] if field != 'namedSkill' else None,
                          bars={0: amounts}, header_tips=tips)
                    table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
            self.combat_table.selectionModel().currentRowChanged.connect(select)
            if players:
                index = next((i for i, p in enumerate(players) if healer_name(p) == selected_name), None)
                if index is None:
                    index = next((i for i, p in enumerate(players) if healer_name(p) in self.occupations), 0)
                self.combat_table.selectRow(index)
            select()
        self.combat_selector.currentIndexChanged.connect(change)
        self.combat_swords.group.idClicked.connect(change)
        self.marginal_order.currentIndexChanged.connect(change)
        self.candidate_selector.currentIndexChanged.connect(change)
        change()

    def _open_marginal_interval(self):
        from window.QtMarginalInterval import show_interval
        show_interval(self, self.marginal)

    def _show_marginal(self, key):
        summary = self.marginal
        people = _mapping(summary.get('players'))
        outer = key == 'outerDps'
        donor = people.get(self.candidate_selector.currentData(), {}) if outer else {}
        strength = donor.get('templateDps') if donor else summary.get('benchmarkDps')
        values = []
        for pid, row in people.items():
            score = row.get(key)
            extra = row.get('benchmarkSupportDps')
            net = row.get('swapDps')
            if donor and row.get('innerDps') is not None:
                extra = donor['templateLossDps'].get(pid, 0.)
                score = row['innerDps'] + extra
                net = strength - score
            values.append((score, row, extra, net))
        direction = -1 if self.marginal_order.currentData() else 1
        values.sort(key=lambda item: (item[0] is None, direction * (item[0] or 0.)))

        if not summary:
            note = '本场未计算边际 DPS，可用原始战斗记录重新解析。'
        else:
            notes = []
            if summary.get('teamDps') is not None:
                notes.append(f"团队 {_dps_text(summary['teamDps'])} DPS")
            if outer:
                if donor:
                    notes.append(f"候补个人可复制输出 {_dps_text(strength)} DPS")
                    if donor.get('templateUnmodeledDamage'):
                        notes.append('该候补的部分伤害缺少增益模型。')
                elif self.benchmark_model == 'active_dps_role_mean':
                    count = summary.get('templateCount', 0)
                    active = summary.get('activeDpsCount', count)
                    amount = '未计算' if strength is None else f'{_dps_text(strength)} DPS'
                    notes.append(f"参战输出均值 {amount}（可用 {count}/{active} 名参战输出）")
                    excluded = summary.get('dpsRoleCount', active) - active
                    if excluded > 0:
                        notes.append(f"全程无可复制个人输出 {excluded} 人，未计入候补。")
                elif self.benchmark_model == 'dps_role_mean':
                    notes.append(f"旧版输出心法人均 {_dps_text(strength)} DPS（含零输出）")
                else:
                    notes.append(f"旧版团均候补 {_dps_text(strength)} DPS（{summary.get('templateCount', 0)} 条纯输出轴）")
                if self.benchmark_model != 'active_dps_role_mean':
                    notes.append('旧版记录，重新解析原日志可更新候补口径。')
                notes.append('外边际越低，换入候补的团伤越高。')
            else:
                notes.append('内边际越低，该队员全程缺席时损失的团伤越少。')
                if summary.get('multiplier') is not None:
                    notes.append(f"单撤损失合计 / 团伤 {summary['multiplier']:.3f}")
            status_text = {'estimated': '装备属性含估算', 'incomplete': '部分伤害归因不完整',
                           'unavailable': '本场无法计算边际 DPS'}.get(summary.get('status'))
            if status_text:
                notes.append(status_text)
            if summary.get('reason') and summary['reason'] not in notes:
                notes.append(summary['reason'])
            if outer and not donor and summary.get('outerReason') and summary['outerReason'] not in notes:
                notes.append(summary['outerReason'])
            note = '   '.join(notes)
        self.marginal_note.setText(self._redact(note))
        headers = ['玩家', '心法', '内边际 DPS', '候补少打', '外边际 DPS', '换人净变化'] if outer else [
            '玩家', '心法', '内边际 DPS', '本人少打', '队友少打']
        rows = []
        for score, p, extra, net in values:
            cells = [self._redact(p.get('name')), _format('occ', p.get('occ')), _dps_text(p.get('innerDps'))]
            if outer:
                cells.extend([_dps_text(extra), _dps_text(score), _dps_text(net, signed=True)])
            else:
                cells.extend([_dps_text(p.get('directDps')), _dps_text(p.get('supportDps'))])
            rows.append(cells)
        header_tips = {2: '全程撤下一名队员时，本人及其队友合计少打的 DPS。'}
        if outer:
            header_tips.update({3: '候补因撤下该队员而失去的 DPS。', 4: '内边际 DPS 加上候补少打的 DPS。',
                                5: '候补满团输出减去外边际 DPS。正数表示换入候补可提高团队 DPS。'})
        _fill(self.combat_table, headers, rows, [p.get('occ') for _, p, _, _ in values],
              bars={0: [score for score, *_ in values]}, header_tips=header_tips)
        self.combat_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)

        def select():
            idx = self.combat_table.currentIndex().row()
            score, player, extra, _ = values[idx] if 0 <= idx < len(values) else (None, {}, None, None)
            self.combat_detail_for.setText(self._redact(player.get('name', '')))
            color = occupation_color(player.get('occ'))
            self.combat_detail_for.setStyleSheet('font-weight:600; color:' + color.name() if color else '')
            self._marginal_details(player, key, score, extra)

        self.combat_table.selectionModel().currentRowChanged.connect(select)
        if values:
            self.combat_table.selectRow(0)
        else:
            select()

    def _marginal_details(self, player, key, score, extra):
        entries = [('本人伤害', row) for row in player.get('directSkills', ())]
        entries.extend(('团辅', row) for row in player.get('effects', ()))
        if key == 'outerDps' and extra:
            entries.append(('候补受益', {'name': '候补从该队员获得的增益', 'dps': extra}))
        entries.sort(key=lambda item: item[1]['dps'], reverse=True)
        amounts = [row['dps'] for _, row in entries]
        percent_label = '占外边际' if key == 'outerDps' else '占内边际'
        _fill(self.combat_skill, ['技能 / 效果', '类别', 'DPS', percent_label],
              ([self._redact(row['name']), kind, _dps_text(row['dps']),
                f"{row['dps'] / score:.1%}" if score else None] for kind, row in entries),
              bars={0: amounts}, tips={(i, 0): row['id'] for i, (_, row) in enumerate(entries) if 'id' in row})
        self.combat_skill.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

        def select():
            idx = self.combat_skill.currentIndex().row()
            effect = entries[idx][1]['id'] if 0 <= idx < len(entries) and entries[idx][0] == '团辅' else None
            details = sorted((r for r in player.get('supportDetails', ()) if r['effect'] == effect),
                             key=lambda r: r['dps'], reverse=True)
            names = [self.names_by_id.get(str(r['recipient']), '未识别队员') for r in details]
            _fill(self.combat_targets, ['受益玩家', '受益技能', 'DPS'],
                  ([self._redact(name), self._redact(row['skillName']), _dps_text(row['dps'])]
                   for row, name in zip(details, names)), [self.occupations.get(name) for name in names],
                  bars={0: [r['dps'] for r in details]}, tips={(i, 1): r['skill'] for i, r in enumerate(details)})
            self.combat_targets.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.combat_skill.selectionModel().currentRowChanged.connect(select)
        if entries:
            self.combat_skill.selectRow(next((i for i, (kind, _) in enumerate(entries) if kind == '团辅'), 0))
        else:
            select()

    def _timeline(self, body):
        from window.QtTimeline import TimelineView
        body.addWidget(TimelineView.from_actor(self.actor, parent=self, mask=self.mask))
    def open_player(self, name):
        if name not in self.occ_results:
            return False
        if hasattr(self, "tabs"):
            self.tabs.setCurrentIndex(self.tabs.count() - 1)
        index = self.player_selector.findData(name)
        if index != self.player_selector.currentIndex():
            self.player_selector.setCurrentIndex(index)
        return True

    def _personal(self, body):
        self.player_selector = QComboBox()
        self.player_selector.setEditable(True)
        self.player_selector.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.player_selector.setMinimumContentsLength(12)
        def player_order(name):
            code = str(self.occupations.get(name) or '')
            replay = _mapping(self.occ_results.get(name, {}).get('result')).get('replay')
            return (name not in self.occ_results, not code.rstrip('w').endswith('h'), not bool(replay))

        for name in sorted(self.names, key=player_order):
            entry = self.occ_results.get(name, {})
            code = self.occupations.get(name)
            text = self._redact(name) + ' · ' + _format('occ', code)
            add_player_choice(self.player_selector, text, name, code)
            if not entry.get('result', {}).get('replay'):
                item = self.player_selector.model().item(self.player_selector.count() - 1)
                item.setForeground(self.player_selector.palette().brush(QPalette.Disabled, QPalette.Text))
                item.setToolTip('通用复盘' if entry else '本场没有个人复盘')
                item.setEnabled(name in self.occ_results)
        if not self.occ_results:
            self.player_selector.setCurrentIndex(-1)
        completer = self.player_selector.completer()
        completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.player_selector.lineEdit().setPlaceholderText('输入角色名筛选')
        self.player_selector.setAccessibleName('搜索参战角色')
        actions = QHBoxLayout()
        actions.addWidget(self.player_selector)
        self.personal_summary = _label()
        actions.addWidget(self.personal_summary, 1)
        self.web_button = QPushButton('查看网页')
        self.web_button.clicked.connect(self._open_personal_web)
        actions.addWidget(self.web_button)
        self.copy_link = QPushButton('复制链接')
        self.copy_link.clicked.connect(self._copy_personal_link)
        actions.addWidget(self.copy_link)
        body.addLayout(actions)
        self.personal_scroll = QScrollArea()
        self.personal_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.personal_scroll.setWidgetResizable(True)
        body.addWidget(self.personal_scroll, 1)
        self.player_selector.currentIndexChanged.connect(self._change_player)
        self._change_player()

    def _change_player(self):
        name = self.player_selector.currentData()
        self.current_player = name
        old = self.personal_scroll.takeWidget()
        if old:
            old.deleteLater()
        self.personal_dashboard, body = _padded_page()
        self.personal_dashboard.setObjectName('personalDashboard')
        body.setContentsMargins(2, 2, 2, 2)
        body.setSpacing(4)
        self.personal_scroll.setWidget(self.personal_dashboard)
        self.personal_timeline = self.skill_table = self.support_table = self.equipment_summary = self.personal_rank = None
        if name not in self.occ_results:
            self.refresh_links()
            self.personal_summary.setText('这场战斗没有生成个人复盘。')
            return
        entry = self.occ_results[name]
        self.result = _mapping(entry.get('result', entry))
        self.refresh_links()
        self.rank = _mapping(entry.get('rank') or self.result.get('rank'))
        overall = _mapping(self.result.get('overall'))
        self.personal_quality = get_record_quality({'overall': overall, 'quality': self.quality})
        summary = [overall.get('battleTimePrint')]
        if overall.get('sumTimeEffPrint'):
            summary.append('有效 ' + str(overall['sumTimeEffPrint']))
        brush = self.player_selector.currentData(Qt.ItemDataRole.ForegroundRole)
        self.player_selector.lineEdit().setStyleSheet('color:' + brush.color().name() if brush else '')
        self.personal_summary.setText(self._redact('  ·  '.join(str(s) for s in summary if s)))

        skills = _mapping(self.result.get('skill'))
        general, healing = _mapping(skills.get('general')), _mapping(skills.get('healer'))
        if self.quality.get('targetProfileUnavailable'):
            general = dict(general, mrdps=None)
        healer = str(entry.get('occ', '')).rstrip('w').endswith('h')
        roster_row = next((r for r in self.roster if r.get('name') == name), {'name': name})
        rdps = self._team_rdps(roster_row)
        if healer:
            axis = _mapping(_mapping(self.result.get('healer')).get('thps')) or self._tracker_player('thps')
            figures = [('healer', 'rhps', 'rHPS', healing.get('rhps', self._tracker_player('rhps').get('hps'))),
                       ('healer', 'thps', 'tHPS', axis.get('hps', healing.get('thps'))),
                       ('healer', 'hps', '面板HPS', healing.get('hps')), ('general', 'rdps', 'rDPS', rdps)]
        else:
            figures = [('general', key, METRICS[key], rdps if key == 'rdps' else general.get(key))
                       for key in ('rdps', 'ndps', 'mrdps', 'mndps')]
        if 'efficiency' in general:
            label = '仅GCD效率' if 'efficiencyNonGcd' in general else '战斗效率'
            figures.append(('general', 'efficiency', label, _format('efficiency', general['efficiency'])))
        if 'efficiencyNonGcd' in general:
            figures.append(('general', 'efficiencyNonGcd', '战斗效率', _format('efficiencyNonGcd', general['efficiencyNonGcd'])))
        rank_label = 'tHPS 百分位' if healer else 'rDPS 百分位'
        figures.append((None, None, rank_label, None))
        band = QFrame()
        band.setStyleSheet('QFrame {background:#edf3f2; border:0;}')
        metrics = QGridLayout(band)
        metrics.setContentsMargins(9, 4, 9, 5)
        metrics.setVerticalSpacing(0)
        for col, (group, key, label, value) in enumerate(figures):
            caption = _label(label)
            caption.setStyleSheet('color:#476562; font-size:11px')
            number = _label(f'{int(value):,}' if isinstance(value, (int, float)) and math.isfinite(value) else _text(value))
            number.setStyleSheet('color:#183e37; font-weight:600')
            if key == 'rdps':
                self.personal_rdps = number
            if key is None:
                self.personal_rank = number
                self._update_personal_rank()
            elif value is not None:
                tip = self._personal_comparison(group, key, label)[2]
                caption.setToolTip(tip)
                number.setToolTip(tip)
            metrics.addWidget(caption, 0, col)
            metrics.addWidget(number, 1, col)
            metrics.setColumnStretch(col, 1)
        body.addWidget(band)

        if healer:
            for key, title in (('thps', '标准 tHPS'), ('thpsCustom', '自定义 tHPS（仅展示）')):
                axis = _mapping(_mapping(self.result.get('healer')).get(key))
                params = axis if 'halfLifeSeconds' in axis else _mapping(_get(self.tracker, key))
                value = axis.get('hps', self._tracker_player(key).get('hps'))
                if value is None or 'halfLifeSeconds' not in params or 'share' not in params:
                    continue
                detail = (f"{title} {value:,.1f} · 时间半衰期 {params['halfLifeSeconds']:g} 秒"
                          f" · 份额 {params['share']:g}")
                axis_label = _label(detail)
                if key == 'thps':
                    axis_label.setToolTip(self._personal_comparison('healer', 'thps', title)[2])
                body.addWidget(axis_label)

        equip = _mapping(self.result.get('equip'))
        equip_line = []
        score = _equipment_score(equip)
        if score != '未读取':
            equip_line.append('装分 ' + score if score.isdigit() else score)
        if equip.get('sketch'):
            equip_line.append(str(equip['sketch']))
        for key, caption in (('critPercent', '会心'), ('critpowPercent', '会效'),
                             ('hastePercent', '加速'), ('overcomePercent', '破防')):
            if key in equip:
                equip_line.append(caption + ' ' + _text(equip[key]))
        if name in self.equipment_issues:
            issue, estimated = self.equipment_issues[name]
            if not issue.get('hasEquipment') and score == '未读取':
                reason = '本次未记录该玩家装备'
            elif issue.get('reason') == 'unparseable':
                reason = '该玩家装备条目解析异常'
            elif issue.get('missingSlots'):
                reason = f'该玩家缺 {len(issue["missingSlots"])} 个装备部位'
            else:
                reason = '该玩家缺少可用装备属性'
            if estimated:
                reason += '，属性采用估算'
            equip_line.insert(0, reason)
        kit = QHBoxLayout()
        self.equipment_summary = _label(self._redact('   ·   '.join(equip_line) or '暂无装备面板'))
        self.equipment_summary.setToolTip(self._redact(self.equipment_source_notes.get(name, '')))
        kit.addWidget(self.equipment_summary, 1)
        details = QPushButton('装备详情')
        details.clicked.connect(lambda: self._open_detail('装备与奇穴', self._equipment))
        kit.addWidget(details)
        body.addLayout(kit)
        body.addWidget(_label('奇穴   ' + format_qixue(self.result.get('qixue'))))

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setChildrenCollapsible(False)
        left, skills_layout = _padded_page()
        right, support_layout = _padded_page()
        for content in (skills_layout, support_layout):
            content.setContentsMargins(0, 0, 0, 0)
            content.setSpacing(2)
        heading = QHBoxLayout()
        heading.addWidget(_label('技能表现'), 1)
        detail = QPushButton('全部指标')
        detail.clicked.connect(lambda: self._open_detail('技能指标', self._skills))
        heading.addWidget(detail)
        skills_layout.addLayout(heading)
        self.skill_table = self._compact_skills(skills, healer)
        skills_layout.addWidget(self.skill_table, 1)
        split.addWidget(left)
        self._support(support_layout)
        split.addWidget(right)
        split.setSizes([600, 365])
        split.setMinimumHeight(132)
        body.addWidget(split, 3)
        self._player_timeline(body)

    def _update_personal_rank(self):
        percent, text, tip = self._player_rank(self.current_player)
        self.personal_rank.setText(text)
        self.personal_rank.setToolTip(tip)
        color = _rank_color(percent).name() if percent is not None else '#526866'
        self.personal_rank.setStyleSheet(f'color:{color}; font-weight:600')

    def _open_detail(self, title, factory):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(740, 486)
        factory(QVBoxLayout(dialog))
        dialog.exec()

    def _tracker_player(self, metric):
        players = _get(self.tracker, metric, {}).get('player', {})
        return next((p for p in players.values() if p.get('name') == self.current_player), {})

    def _personal_comparison(self, group, key, label):
        info = _mapping(_mapping(self.rank.get(group)).get(key))
        if ((group == 'general' and key in ('rdps', 'ndps', 'mrdps', 'mndps')) or
                (group == 'healer' and key in ('rhps', 'thps', 'hps'))):
            comparison = self._metric_comparison(self.current_player, key)
            if comparison or key in ('rdps', 'thps'):
                percent, _, tip = self._logs_rank(self.current_player, key)
                return percent, comparison.get('num') if percent is not None else None, tip
            info = _mapping(_mapping(self.rank.get('stat')).get(key)) or info
        percent, count = info.get('percent'), info.get('num')
        if (self.personal_quality['rankEligible'].get(key, True) and is_valid_rank(percent)
                and percent <= 100 and type(count) is int and count > 0):
            return percent, count, (f'线上 Logs · 同版本、同难度、同首领、同心法\n'
                                   f'{SKILLS.get(group, group)} · {label} 第 {percent:.0f} 百分位，样本 {count} 人')
        return None, None, f'{label} 暂无可比较的线上百分位。'

    def _compact_skills(self, skills, healer):
        groups = [(key, _mapping(value)) for key, value in skills.items()
                  if key not in ('general', 'healer') and isinstance(value, Mapping) and value]
        if groups:
            selected = [(k, skills[k]) for k in SKILL_ICONS if k in skills]
            if selected:
                selected.extend((k, v) for k, v in groups if k in SKILL_DISPLAY_FIELDS and k not in SKILL_ICONS)
            cards = []
            for key, raw_fields in selected or groups:
                name = SKILLS.get(key, key)
                count_key = 'allNum' if key == 'zxyz' else 'num'
                display_keys = SKILL_DISPLAY_FIELDS.get(key, {})
                fields = {display_keys.get(k, k): v for k, v in raw_fields.items()}
                title = name + (f' ×{fields[count_key]}' if count_key in fields else '')
                metrics = [(caption, self._render(field, fields[field]))
                           for field, caption in (('buffUptime', '覆盖'), ('raidCover', '全团护盾'), ('HPS', 'HPS'),
                               ('wholeFightStack', '全程平均层数'), ('dps', 'DPS'), ('cover', '覆盖'),
                               ('effRate', '有效'), ('delay', '延迟ms'), ('numPerSec', '每秒次数'))
                           if field in fields]
                if not metrics:
                    metrics = [(LABELS.get(k, k), self._render(k, v)) for k, v in fields.items()
                               if k not in (count_key, 'score', 'delaySamples')]
                lines = [title] + [f'{caption} {value}' for caption, value in metrics[:2]]
                if 'ticks' in fields and len(lines) > 1:
                    lines[1] = f"{fields['ticks']}跳 · {lines[1]}"
                details = [name]
                for field, value in raw_fields.items():
                    if field == 'score':
                        continue
                    display_key = display_keys.get(field, field)
                    label = LABELS.get(display_key, display_key)
                    line = f'{label}  {self._render(display_key, value)}'
                    percent, count, _ = self._personal_comparison(key, field, label)
                    if percent is not None:
                        line += f' · 线上第 {percent:.0f} 百分位，样本 {count} 人'
                    details.append(line)
                tooltip = '\n'.join(details)
                icon = QIcon(get_icon_path(SKILL_ICONS[key])) if key in SKILL_ICONS else QIcon()
                cards.append(('\n'.join(lines), icon, tooltip))
            return _SkillCards(cards)
        data = self._tracker_player('hps' if healer else 'ndps')
        skills = sorted(_mapping(data.get('namedSkill')).items(), key=lambda row: row[1].get('sum', 0), reverse=True)
        table = _table()
        _fill(table, ['技能', '次数', '治疗量' if healer else '伤害量', '占比'],
              ([self._redact(key), row.get('num'), row.get('sum'),
                _format('percent', row.get('percent'))] for key, row in skills))
        return table

    def refresh_links(self):
        if hasattr(self, 'web_button'):
            has_link = self.personal_url() is not None
            self.web_button.setVisible(has_link)
            self.copy_link.setVisible(has_link)

    def personal_url(self):
        """Use the address already obtained by the desktop worker; opening a result never needs network I/O."""
        if not self.current_player:
            return None
        short_id = _get(self.result.get('overall', {}), 'shortID')
        code = self.occ_results[self.current_player].get('occ')
        route = OCC_PINYIN_DICT.get(str(code))
        if not route or route == 'unknown' or not re.fullmatch(r'[1-9][0-9]{0,17}', str(short_id)):
            return None
        widget = self
        base = None
        while widget and not base:
            base = getattr(widget, 'logs_url', None)
            widget = widget.parentWidget()
        if base:
            url = QUrl(str(base))
        else:
            data = FALLBACK_ADDRESS['logs']
            url = QUrl()
            url.setScheme(data['scheme'])
            url.setHost(data['host'])
            url.setPort(data['port'])
        url.setPath(f'/{route}/{short_id}')
        return url

    def _copy_personal_link(self):
        url = self.personal_url()
        if url:
            QApplication.clipboard().setText(url.toString())

    def _open_personal_web(self):
        url = self.personal_url()
        if url:
            QDesktopServices.openUrl(url)

    def _skills(self, body):
        table = _table()
        rows = []
        skills = _mapping(self.result.get('skill'))
        metric_order = ('rhps', 'thps', 'hps', 'ohps', 'rdps', 'ndps', 'mrdps', 'mndps',
                        'num', 'numPerSec', 'delay', 'HPS', 'cover', 'effRate', 'efficiency', 'efficiencyNonGcd')
        order = {key: i for i, key in enumerate(metric_order)}
        for group in sorted(skills, key=lambda k: (k not in ('general', 'healer'), k != 'general')):
            fields = _mapping(skills[group])
            for key in sorted(fields, key=lambda k: order.get(k, len(order))):
                if key in ('score', 'exp', 'experience', 'ahps', 'chps'):
                    continue
                value = fields[key]
                display_key = SKILL_DISPLAY_FIELDS.get(group, {}).get(key, key)
                label = LABELS.get(display_key, display_key)
                if key == 'num' and 'ticks' in fields:
                    label = '有效施放次数'
                if key == 'healingEvents' and 'ticks' in fields:
                    label = '有治疗量的目标结算次数'
                if group == 'general' and key == 'efficiency' and 'efficiencyNonGcd' in fields:
                    label = '仅GCD效率'
                if group == 'healer' and key in ('heal', 'healEff'):
                    label = '原始 HPS（旧字段）' if key == 'heal' else '有效 HPS（旧字段）'
                if group == 'general' and key == 'rdps':
                    roster_row = next((r for r in self.roster if r.get('name') == self.current_player), {'name': self.current_player})
                    value = self._team_rdps(roster_row)
                if group == 'general' and key == 'mrdps' and self.quality.get('targetProfileUnavailable'):
                    value = None
                percentile, samples, tip = self._personal_comparison(group, key, label)
                rows.append([SKILLS.get(group, group), label, self._render(display_key, value), percentile, samples, tip])
        filter_bar = QHBoxLayout()
        filter_bar.addWidget(_label('技能'))
        selector = QComboBox()
        selector.addItem('全部技能', None)
        for group in dict.fromkeys(row[0] for row in rows):
            selector.addItem(group, group)
        filter_bar.addWidget(selector)
        filter_bar.addStretch()
        body.addLayout(filter_bar)
        def populate():
            group = selector.currentData()
            filtered = [r for r in rows if group is None or r[0] == group]
            _fill(table, ['技能', '指标', '数值', '指标百分位', '样本数'],
                  ([*r[:3], f'{r[3]:.0f}%' if r[3] is not None else None, r[4]] for r in filtered),
                  tips={(i, col): r[5] for i, r in enumerate(filtered) for col in (2, 3, 4)},
                  ranks={(i, 3): r[3] for i, r in enumerate(filtered) if r[3] is not None})
        selector.currentIndexChanged.connect(populate)
        populate()
        body.addWidget(table)
        if not rows:
            body.addWidget(_label('此版本没有记录技能统计。'))

    def _equipment(self, body):
        equip = _mapping(self.result.get('equip'))
        if source := self.equipment_source_notes.get(self.current_player):
            body.addWidget(_label(source))
        if equip.get('available') in (0, False) or not equip:
            body.addWidget(_label('未记录可展示的装备面板。'))
        else:
            table = _table()
            shown = [(k,v) for k,v in equip.items() if k not in ('raw', 'available')]
            _fill(table, ['装备属性', '数值'],
                  (['装备评分' if k == 'score' else LABELS.get(k, k), self._render(k, value)]
                   for k, value in shown),
                  tips={(i, col): forge_tooltip(value) for i, (k, value) in enumerate(shown) if k == 'forge' for col in (0, 1)})
            body.addWidget(table)
        if isinstance(equip.get('raw'), str) and equip['raw']:
            button = QPushButton('复制配装数据')
            button.clicked.connect(lambda: QApplication.clipboard().setText(equip['raw']))
            body.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        body.addWidget(_label('奇穴'))
        body.addWidget(_label(format_qixue(self.result.get('qixue'))))
        body.addStretch()

    def _support(self, body):
        sections = {}
        healing_sections = set()
        sword_sections = {}
        for key, title in [('healer', '团队治疗'), ('dps', '团队专项')]:
            rows = _mapping(self.result.get(key)).get('table')
            if rows:
                rows = [row for row in rows if isinstance(row, Mapping)]
                if key == 'healer':
                    sections[title] = [row for row in rows if not sword_number(row)]
                    if any('rhps' in row or 'thps' in row for row in rows):
                        healing_sections.add(title)
                    if self.boss == '田承嗣':
                        sword_sections[title] = {n: [row for row in rows if sword_number(row) == n]
                                                  for n in sword_numbers(rows)}
                else:
                    sections[title] = rows
        for key, title in [('rhps', 'rHPS'), ('thps', '标准 tHPS'), ('thpsCustom', '自定义 tHPS')]:
            player = _mapping(_mapping(self.result.get('healer')).get(key)) or self._tracker_player(key)
            views = {0: player}
            if self.boss == '田承嗣':
                for row in healing_players(_get(self.tracker, key, {})).values():
                    n = sword_number(row)
                    if n and healer_name(row) == self.current_player:
                        views[n] = row
            for n, source in views.items():
                skills = _mapping(source.get('namedSkill'))
                details = {title + ' 技能明细': [dict(stats, 技能=name)
                           for name, stats in sorted(skills.items(), key=lambda item: -item[1]['sum'])]}
                if key != 'rhps':
                    details[title + ' 渠道'] = _thps_channels(source)
                for section, rows in details.items():
                    if n:
                        sword_sections.setdefault(section, {})[n] = rows
                    if rows:
                        sections.setdefault(section, rows if n == 0 else [])
                        healing_sections.add(section)
        from tools.HealingSegments import segment_label
        scores = self.result.get('healer',{}).get('segments',{}).get('scores',{})
        if not scores:
            scores = _mapping(_get(self.actor,'segmentScores')).get(self.current_player,{})
        if scores:
            sections['区间治疗'] = [{'name':segment_label(part),'part':part,**values} for part,values in scores.items()]
            healing_sections.add('区间治疗')
        for key, title in [('boost', '增益贡献'), ('fraction', '伤害构成')]:
            data = self.result.get(key)
            if key == 'fraction':
                data = _get(data, 'table')
            if isinstance(data, Mapping) and data:
                sections[title] = [dict(_mapping(v), name=k) for k, v in data.items()]
        if not sections:
            for metric, field, title in [('rdps', 'namedSource', '增益贡献'), ('ndps', 'namedTarget', '伤害目标')]:
                records = _mapping(self._tracker_player(metric).get(field))
                if records:
                    sections[title] = [dict(_mapping(v), name=k) for k, v in sorted(records.items(),
                                       key=lambda row: row[1].get('sum', 0), reverse=True)]
        selector = QComboBox()
        selector.addItems(list(sections))
        self.support_table = _table()
        if not sections:
            body.addWidget(_label('团队专项'))
            body.addWidget(_label('本场没有专项记录。'))
            body.addStretch()
            return
        choices = QHBoxLayout()
        choices.addWidget(selector)
        self.support_swords = _SwordSelector()
        choices.addWidget(self.support_swords)
        choices.addStretch()
        healing_guide = _healing_guide_button()
        choices.addWidget(healing_guide)
        body.addLayout(choices)
        body.addWidget(self.support_table, 1)
        def populate():
            section = selector.currentText()
            healing_guide.setVisible(section in healing_sections)
            alternatives = sword_sections.get(section, {})
            sword = self.support_swords.for_numbers(alternatives)
            rows = [r for r in alternatives.get(sword, sections[section]) if isinstance(r, Mapping)]
            visible = list(dict.fromkeys(k for row in rows for k in row if k not in
                           ('score', 'scoreRank', 'exp', 'experience', 'heal', 'healEff', 'occ')))
            first = [k for k in ('name', '技能', 'rhps', 'thps', 'hps', 'damage', 'sum', 'num', 'percent') if k in visible]
            keys = first + [k for k in visible if k not in first]
            tips = {}
            if section == '区间治疗':
                keys = [k for k in ('name','rhps','thps') if k in visible]
                for i,r in enumerate(rows):
                    for col,metric in enumerate(keys[1:],1):
                        if metric in r:
                            tips[i,col] = self._segment_tip(self.current_player,r['part'],metric)
            if section == '团队治疗':
                keys = [k for k in ('name', 'rhps', 'thps', 'hps', 'ohps') if k in visible]
                for i,r in enumerate(rows):
                    for col,metric in enumerate(keys):
                        if metric in ('rhps','thps') and metric in r:
                            name = healer_name(r)
                            tips[i,col] = (self._segment_tip(name,f'Sword{sword}',metric) if sword
                                           else self._logs_rank(name,metric)[2])
            _fill(self.support_table, [LABELS.get(k, k) for k in keys],
                  ([self._render(k, healer_name(r) if sword and k == 'name' else r.get(k))
                    for k in keys] for r in rows),
                  [self.occupations.get(r.get('name')) or r.get('occ') for r in rows] if 'name' in keys else None, tips=tips)
        selector.currentIndexChanged.connect(populate)
        self.support_swords.group.idClicked.connect(populate)
        populate()

    def _player_timeline(self, body):
        from window.QtTimeline import TimelineView
        if (not self.result.get('replay') and not _get(self.actor, 'personalTimelines', {}).get(self.current_player)
                and not hasattr(self.actor, 'bld')):
            body.addWidget(_label('这份复盘没有可归属的个人技能记录。'))
            return
        self.personal_timeline = TimelineView.from_actor(self.actor, player=self.current_player,
                                                         parent=self.personal_dashboard, compact=True, mask=self.mask)
        self.personal_timeline.setMinimumHeight(190)
        body.addWidget(self.personal_timeline, 4)
