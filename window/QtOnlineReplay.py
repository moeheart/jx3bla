"""Read a published personal replay without adding a synthetic fight to the local library."""
import re
from urllib.request import urlopen

from PySide6.QtCore import QThreadPool, Qt, QUrl, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout

from Constants import OCC_NAME_DICT, OCC_PINYIN_DICT, get_api_url
from tools.ChannelRank import display_channel_groups, display_channel_result
from tools.HealingRank import recorded_standard_thps
from tools.HttpJson import json_request, read_http_json
from tools.RecordQuality import is_valid_rank, parse_statistics, rhps_absorb_only
from window.QtResults import BattleView
from window.QtSettings import RequestJob


def _occupation(result, name):
    # Older public replies omit the spec code but retain the player's own row or report title.
    for section in ('healer', 'dps'):
        for row in result.get(section, {}).get('table', []):
            if isinstance(row, dict) and row.get('name') == name:
                code = str(row.get('occ', ''))
                if OCC_PINYIN_DICT.get(code, 'unknown') != 'unknown':
                    return code
    title = result.get('overall', {}).get('edition', '').split('复盘')[0]
    for code, label in OCC_NAME_DICT.items():
        if title == label:
            return code
    for skill, code in (('hxpy', '5h'), ('zwjt', '6h'), ('zhi', '22h'), ('longwu', '2h'), ('dgsn', '212h')):
        if skill in result.get('skill', {}):
            return code
    return '0'


def load_public_replay(identifier):
    if not re.fullmatch(r'[1-9][0-9]{0,9}', identifier):
        raise ValueError('请输入有效的复盘编号。')
    with urlopen(json_request(get_api_url('/getReplayPro', {'id': identifier})), timeout=15) as response:
        reply = read_http_json(response)
    if not isinstance(reply, dict) or reply.get('available') != 1:
        raise ValueError(reply.get('text', '未找到公开复盘。') if isinstance(reply, dict) else '服务返回格式异常。')
    raw = reply.get('raw')
    report = raw if isinstance(raw, dict) else parse_statistics(raw)
    result = display_channel_result(report.get('result', report))
    overall = result.get('overall') or {}
    name = overall.get('playerID') or overall.get('name') or '未记录角色'
    if not any(result.get(k) for k in ('skill', 'replay', 'equip', 'qixue', 'healer', 'dps')):
        raise ValueError('这份旧记录缺少可展示的个人复盘数据。')
    rank = reply.get('rank') or result.get('rank') or {}
    rank = display_channel_groups(parse_statistics(rank) if isinstance(rank, str) else rank)
    code = _occupation(result, name)
    quality = reply.get('quality') or {}
    comparisons = {}
    eligible = quality.get('rankEligible', {})
    # Old replies may provide just one leaderboard metric. Skill distributions
    # under general.* use a separate population and remain in the personal view.
    for metric in ('rdps', 'ndps', 'mrdps', 'mndps', 'rhps', 'hps', 'thps'):
        if not eligible.get(metric, True) or (metric == 'rhps' and rhps_absorb_only(result)):
            continue
        if metric == 'thps' and recorded_standard_thps(result, overall.get('map'), overall.get('boss'))[0] is None:
            continue
        group = 'healer' if metric == 'thps' else 'stat'
        info = rank.get(group, {}).get(metric)
        if not isinstance(info, dict):
            continue
        percent, count = info.get('percent'), info.get('num')
        if is_valid_rank(percent) and percent <= 100 and type(count) is int and count > 0:
            comparisons[metric] = dict(scope='logs', metric=metric, num=count, percent=percent)
            if metric == 'rdps':
                comparisons[metric]['basis'] = quality.get('rdpsRankBasis')
    return dict(bossAnalyseName=overall.get('boss'), mapDetail=overall.get('map'),
                detail={'quality': quality}, attributeStatus=overall.get('attributeStatus', {}),
                displayRanks={name: comparisons} if comparisons else {},
                occResult={name: {'occ': code, 'result': result, 'rank': rank}})


class OnlineReplayDialog(QDialog):
    def __init__(self, parent=None, *, mask=False):
        super().__init__(parent)
        self.setWindowTitle('在线个人复盘')
        self.mask = mask
        self.job = None
        self.layout_box = QVBoxLayout(self)
        self.lookup = QHBoxLayout()
        self.lookup.addWidget(QLabel('复盘编号'))
        self.identifier = QLineEdit()
        self.identifier.setPlaceholderText('输入公开个人复盘的 ID')
        self.identifier.setToolTip('旧版 32 位哈希可在浏览器中打开。')
        self.lookup.addWidget(self.identifier, 1)
        self.load_button = QPushButton('加载复盘')
        self.load_button.setDefault(True)
        self.load_button.clicked.connect(self._load)
        self.lookup.addWidget(self.load_button)
        self.layout_box.addLayout(self.lookup)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.layout_box.addWidget(self.status)
        self.view = None
        self.resize(480, 95)

    @Slot(bool)
    def set_name_mask(self, masked):
        self.mask = masked
        if self.view is not None:
            self.view.set_name_mask(masked)

    def _load(self):
        if self.job:
            return
        identifier = self.identifier.text().strip()
        if re.fullmatch(r'[0-9a-fA-F]{32}', identifier):
            job = RequestJob('web', lambda: get_api_url('/showReplayPro.html', {'id': identifier}))
        elif re.fullmatch(r'[1-9][0-9]{0,9}', identifier):
            job = RequestJob('replay', lambda: load_public_replay(identifier))
        else:
            self.status.setText('请输入有效的复盘编号。')
            return
        if self.view:
            self.view.hide()
        self.setWindowTitle('在线个人复盘')
        self.job = job
        self.status.setText('正在读取公开复盘…')
        self.load_button.setEnabled(False)
        self.identifier.setEnabled(False)
        job.signals.completed.connect(self._loaded, Qt.ConnectionType.QueuedConnection)
        QThreadPool.globalInstance().start(job)

    @Slot(str, object, str)
    def _loaded(self, source, data, error):
        self.job = None
        self.load_button.setEnabled(True)
        self.identifier.setEnabled(True)
        if error:
            self.status.setText(f'读取失败：{error}')
            return
        if source == 'web':
            opened = QDesktopServices.openUrl(QUrl(data))
            self.status.setText('已在浏览器打开复盘。' if opened else '无法打开系统浏览器。')
            return
        try:
            view = BattleView(data, self, personal_only=True, mask=self.mask)
        except (AttributeError, KeyError, TypeError, ValueError, IndexError):
            self.status.setText('这份记录的数据格式无法显示。')
            return
        if self.view:
            self.layout_box.removeWidget(self.view)
            self.view.deleteLater()
        else:
            self.resize(980, 720)
        self.view = view
        self.layout_box.addWidget(view, 1)
        self.status.clear()
        self.setWindowTitle('在线个人复盘 · ' + self.identifier.text().strip())
