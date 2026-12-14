"""Opt-in, local-first loot collection and inspection of the actual upload payload."""
from collections import Counter
from datetime import datetime
import hashlib

from PySide6.QtCore import QCoreApplication, QEvent, Qt, QThreadPool, QUrl, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHBoxLayout, QLabel, QMessageBox,
                               QPlainTextEdit, QPushButton, QTabWidget, QVBoxLayout, QWidget)

from data import LootClient
from data.LootCatalog import BOSSES, LOOT_REVISION, MAPS
from data.LootScanner import scan
from data.ReplayLibrary import find_recorder_root
from window.QtSettings import RequestJob

INTRO='本功能是为了通过大数据收集，反推出游戏中的物品掉率。用户在贡献自己的掉落数据之后，就可以看到统计结果。'
PRIVACY=('警长只读本机战斗日志和茗伊备份中的系统物品消息、团队及房间的开拍与清算记录。'
         '可先在「本地核对」查看分配情况。'
         '仅在确认上传后发送副本、首领、时间、战斗标识、解析版本和物品计数。'
         '聊天原文、角色名、出价和物品链接编号不会上传。')
KEEP_OPEN='查看统计时请保持警长客户端运行。'
PREVIEW_INTRO=('本地复测 · 掉落数据只发往本机测试服务。本地贡献不计入正式统计，也不改变正式查看权限。'+KEEP_OPEN)
PREVIEW_SCAN='每次解析都从本赛季开始重新扫描，不读取或修改正式扫描进度。同一场反复上传到本机只计一次。'


def local_report(sessions,combat_only):
    def counts(items,shared=None):
        labels=[]
        for name,qty in items.items():
            label=name if qty==1 else f'{name} ×{qty}'
            if shared and name in shared:
                label+=f'（其中 {shared[name]} 件按分配批次推定首领）' if shared[name]<qty else '（图鉴多源，按分配批次推定首领）'
            labels.append(label)
        return '、'.join(labels)
    lines=[]
    for session in sorted(sessions,key=lambda s:s['start'],reverse=True):
        date=datetime.fromtimestamp(session['start']).strftime('%Y-%m-%d %H:%M')
        lines.append(f"{date}　{MAPS[session['map']]}")
        distribution=session.get('distribution') or {}
        if distribution:
            lines.append(f"  系统分配　{distribution['count']} 条，共 {distribution['units']} 件。"
                         f"其中 {distribution['paired']} 条已匹配获得记录，配对物品只计一次。")
        for record in session['records']:
            boss=record['boss']
            shared=distribution.get('shared',{}).get(boss)
            lines.append(f"  {BOSSES[boss-1]}　{counts(record['items'],shared)}")
            if record['bonus']:
                lines.append('    额外掉落　'+counts(record['bonus']))
            if record['inferred']:
                estimates = []
                for name, total in record['inferred'].items():
                    amount = counts({name: total})
                    confirmed = max(record['items'].get(name, 0), record['bonus'].get(name, 0))
                    if confirmed:
                        amount += f'（含已确认 {confirmed} 件）'
                    if distribution.get('tails',{}).get(boss)==name:
                        amount+='（按链接编号排在批次末位的 1 件为加掉候选）'
                    estimates.append(amount)
                lines.append('    来源推定　'+'、'.join(estimates))
        if session['incomplete']:
            label = '常规件数不符，仅本地核对' if distribution else '常规件数不足'
            lines.append('  '+label+'　'+'、'.join(session['incomplete']))
        for name,seconds in session['ranged']:
            timing=f'（垂天浮屠宝箱出现后 {seconds} 秒，来源推定）' if seconds is not None and 0<=seconds<=90 else '（箱来源待核）'
            lines.append(f'  同场暗器　{name}{timing}')
        remaining=Counter(session['unassigned'])
        for field,label in (('stage','阶段箱候选'),('mixed','混合批次')):
            if group:=distribution.get(field):
                lines.append(f'  {label}（未归首领，仅本地核对）　'+counts(group))
                remaining-=Counter(group)
        if remaining:
            lines.append('  同场另见（开拍或分配线索）　'+counts(remaining))
        lines.append('')
    for entry in sorted(combat_only,key=lambda s:s['start'],reverse=True):
        date=datetime.fromtimestamp(entry['start']).strftime('%Y-%m-%d %H:%M')
        bosses='、'.join(BOSSES[b-1] for b in entry['bosses'])
        lines.append(f"{date}　{MAPS[entry['map']]}　仅见战斗记录　{bosses}")
    return '\n'.join(lines) or '本次没有找到可核对的场次。'


def offer_loot(window):
    config=window.config
    if config.item['general'].get('lootintro90'):return
    msg=QMessageBox(window)
    msg.setOption(QMessageBox.Option.DontUseNativeDialog)
    preview=LootClient.preview_mode()
    msg.setWindowTitle('本地复测 · 掉率推算' if preview else '9.0 新功能 · 掉率推算')
    msg.setTextFormat(Qt.TextFormat.RichText)
    intro=PREVIEW_INTRO if preview else INTRO
    msg.setText(f'<p>{intro}</p><p style="color:#b21e22">{PRIVACY}</p>')
    open_button=msg.addButton('打开本地复测' if preview else '打开掉率推算',QMessageBox.ButtonRole.AcceptRole)
    msg.addButton('稍后',QMessageBox.ButtonRole.RejectRole)
    msg.exec()
    if not preview:
        try:config.saveSettings({'general':{'lootintro90':1}})
        except OSError as exc:QMessageBox.warning(window,'提示状态未保存',str(exc))
    if msg.clickedButton()==open_button:window.open_loot_rates()


class LootDialog(QDialog):
    progress=Signal(str)

    def __init__(self,config,parent=None):
        super().__init__(parent)
        self.config=config
        self.records=None
        self.batches=[]
        self.scope=''
        self.job=None
        self.pool = QThreadPool(self)
        QCoreApplication.instance().aboutToQuit.connect(self.finish_pending)
        self.preview=LootClient.preview_mode()
        self.setWindowTitle('掉率推算 · 本地复测' if self.preview else '掉率推算')
        self.resize(790,610)
        layout=QVBoxLayout(self)
        notices=((PREVIEW_INTRO,'#b21e22'),(PREVIEW_SCAN,''),(PRIVACY,'')) if self.preview else (
            (INTRO,''),(PRIVACY,'#b21e22'),('请求头另带掉率专用匿名用户标识，用于核对贡献和七天查看权限。',''))
        for caption,color in notices:
            label=QLabel(caption);label.setWordWrap(True)
            if color:label.setStyleSheet(f'color:{color};font-weight:bold')
            layout.addWidget(label)
        buttons=QHBoxLayout()
        self.scan_button=QPushButton('重新扫描本赛季' if self.preview else '解析本机掉落'); self.scan_button.clicked.connect(self.start_scan)
        self.send_button=QPushButton('上传到本机' if self.preview else '确认上传');self.send_button.clicked.connect(self.send)
        self.stats_button=QPushButton('打开本地统计' if self.preview else '打开统计列表');self.stats_button.clicked.connect(self.stats)
        for b in (self.scan_button,self.send_button,self.stats_button):buttons.addWidget(b)
        self.send_button.setEnabled(False)
        layout.addLayout(buttons)
        self.status=QLabel('先扫描本赛季掉落，再核对发往本机的 JSON。' if self.preview else '解析完成后，可先核对将要上传的 JSON。')
        self.status.setWordWrap(True);layout.addWidget(self.status)
        self.progress.connect(self.status.setText,Qt.ConnectionType.QueuedConnection)
        self.tabs=QTabWidget()
        page=QWidget(); body=QVBoxLayout(page)
        self.batch=QComboBox();self.batch.currentIndexChanged.connect(self.show_batch)
        self.batch.hide();body.addWidget(self.batch)
        self.json=QPlainTextEdit();self.json.setReadOnly(True);body.addWidget(self.json)
        self.local=QPlainTextEdit();self.local.setReadOnly(True)
        self.tabs.addTab(page,'本机上传正文' if self.preview else '上传正文');self.tabs.addTab(self.local,'本地核对')
        layout.addWidget(self.tabs)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        actions.button(QDialogButtonBox.StandardButton.Close).setText('关闭')
        actions.rejected.connect(self.reject)
        layout.addWidget(actions)

    def run_job(self,name,fn):
        if self.job:return
        self.job=RequestJob(name,fn)
        self.job.signals.completed.connect(self.job_finished,Qt.ConnectionType.QueuedConnection)
        for button in (self.scan_button,self.send_button,self.stats_button):button.setEnabled(False)
        self.pool.start(self.job)

    @Slot()
    def finish_pending(self):
        if self.job is not None:
            # The operator may close both windows before an accepted upload replies.
            # Deliver its completion so the confirmed checkpoint reaches disk.
            self.hide()
            self.pool.waitForDone()
            QCoreApplication.sendPostedEvents(self, QEvent.Type.MetaCall)

    def start_scan(self):
        self.status.setText('正在查找本机茗伊聊天库…')
        self.records=None;self.batches=[];self.batch.clear();self.json.clear();self.local.clear()
        general=self.config.item['general']
        game_path=general.get('jx3path','')
        saved=None if self.preview else (general.get('lootscanscope'),general.get('lootscanneduntil',0))
        def work():
            root=find_recorder_root(game_path)
            if root is None:raise ValueError('未找到茗伊数据目录，请在设置中选择游戏安装位置。')
            scope,cursor='',0
            if saved is not None:
                scope=hashlib.sha256(f'{str(root).casefold()}\n{LootClient.origin()}\n{LOOT_REVISION}'.encode()).hexdigest()
                if saved[0]==scope:cursor=saved[1]
            return scope,scan(root,cursor,progress=self.progress.emit)
        self.run_job('scan',work)

    def send(self):
        if self.records and self.batches:
            self.run_job('upload',lambda:LootClient.upload(self.config,self.batches,self.progress.emit))

    def stats(self):
        self.status.setText('正在连接本机测试服务…' if self.preview else '正在核对查看权限…')
        self.run_job('stats',lambda:LootClient.statistics_url(self.config))

    def save_checkpoint(self):
        if self.preview:return
        self.config.saveSettings({'general':{'lootscanneduntil':self.records['checkpoint'],'lootscanscope':self.scope}})

    @Slot(int)
    def show_batch(self,index):
        if 0<=index<len(self.batches):self.json.setPlainText(self.batches[index].decode('utf8'))

    @Slot(str,object,str)
    def job_finished(self,name,value,error):
        self.job=None
        self.scan_button.setEnabled(True);self.stats_button.setEnabled(True)
        self.send_button.setEnabled(bool(self.batches) and self.records is not None)
        if error:
            self.status.setText(f'本地复测失败，可重试。{error}' if self.preview else error);return
        try:
            if name=='scan':
                self.scope,self.records=value
                self.batches=LootClient.prepare(self.records['battles'])
                self.batch.addItems([f'第 {i+1} 批' for i in range(len(self.batches))])
                self.batch.setVisible(len(self.batches)>1);self.show_batch(0)
                self.local.setPlainText(local_report(self.records['sessions'],self.records['combat_only']))
                self.tabs.setCurrentIndex(0)
                if self.batches:
                    count=len(self.records['battles'])
                    self.status.setText(f'可上传 {count} 场首领到本机。请核对下方 JSON。' if self.preview else
                                        f'可上传 {count} 场首领。下方是将原样发送的 JSON。')
                    self.send_button.setEnabled(True)
                else:
                    self.save_checkpoint()
                    self.status.setText('未找到完整首领清单。若最近十分钟仍有分配，稍后可重新扫描本赛季。' if self.preview else
                                        '没有新的完整首领清单。最近十分钟仍有分配的场次会在下次检查。')
            elif name=='upload':
                new,credit,expires=value
                self.save_checkpoint()
                if self.preview:
                    known=len(self.records['battles'])-new
                    self.status.setText(f'本地上传完成。去重后新增 {new} 场，已有 {known} 场。本地首次贡献 {credit} 场。'+KEEP_OPEN)
                else:
                    expiry=datetime.fromtimestamp(expires).strftime('%Y-%m-%d %H:%M') if expires else '未开通'
                    self.status.setText(f'上传完成。全服新增 {new} 场，本人首次贡献 {credit} 场。查看期限至 {expiry}。下方保留实际上传正文。')
                self.records=None;self.send_button.setEnabled(False)
                self.tabs.setCurrentIndex(0)
            elif self.isVisible():
                opened=QDesktopServices.openUrl(QUrl(value))
                success='已打开本地统计。'+KEEP_OPEN if self.preview else '已打开掉率统计列表。'
                self.status.setText(success if opened else '无法启动浏览器，请重试。')
            else:
                self.status.setText('可点击「打开本地统计」查看掉率。'+KEEP_OPEN if self.preview else '可点击「打开统计列表」查看掉率。')
        except (OSError,ValueError) as exc:
            self.status.setText(f'本地复测失败，可重试。{exc}' if self.preview else f'进度未保存，下次可安全重试。{exc}')
