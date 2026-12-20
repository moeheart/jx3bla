"""Desktop entry point and the network protocol used by replay sessions."""
import gzip
import http.client
import json
import sys
import urllib.parse
import urllib.request

from Constants import EDITION, get_api_url
from data.UploadTransport import upload_pacer, upload_request


def get_upload_timeout(payload_bytes):
    """Budget a combined form at 16 KiB/s plus 60 seconds for its response.

    urllib applies this one timeout to blocking socket operations, not to a
    separate connection/read phase or the total transaction. Keep it bounded.
    """
    transfer_seconds = (payload_bytes + 16 * 1024 - 1) // (16 * 1024)
    return min(600, max(120, transfer_seconds + 60))


class MainWindow:
    """Upload queue shared by the desktop analysis session and protocol callers."""

    def __init__(self, notice=None):
        self.uploadData = []
        self.notice = notice

    def setNotice(self, update):
        if self.notice:
            self.notice(update)

    def loadWindow(self):
        from window.QtDesktop import run
        return run()

    def addUploadData(self, uploadData):
        '''
        增加一个需要上传的数据.
        '''
        n = len(self.uploadData)
        uploadData["id"] = n
        self.uploadData.append(uploadData)

    def executeUploadData(self):
        '''
        执行数据上传.
        '''

        if "beta" in EDITION:
            return
        if not self.uploadData:
            self.setNotice({"t1": "没有待上传的记录。", "c1": "#000000",
                            "t2": "请先分析一场已通关的战斗。", "c2": "#000000"})
            return

        actualData = {"data": []}
        for line in self.uploadData:
            singleData = {"type": line["type"], "data": line["data"], "id": line["id"]}
            actualData["data"].append(singleData)

        self.setNotice({"t1": "正在准备上传数据……", "c1": "#000000"})

        try:
            form = urllib.parse.urlencode({'jdata': json.dumps(actualData)}).encode('utf-8')
            # The receiver still processes the full batch, so keep its existing time budget.
            timeout = get_upload_timeout(len(form))
            body = gzip.compress(form, compresslevel=6, mtime=0)
            self.setNotice({"t1": f"正在上传 {len(actualData['data'])} 份记录 · "
                                  f"{len(form)/1024:,.1f} KiB → {len(body)/1024:,.1f} KiB · "
                                  f"上限 {upload_pacer.kib_s} KiB/s", "c1": "#000000"})
            del form
            request = upload_request(get_api_url('/uploadCombinedData'), body, headers={
                'Content-Type': 'application/x-www-form-urlencoded',
                'Content-Encoding': 'gzip',
            })
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                res = json.load(resp)
            if not isinstance(res, dict) or res.get("status") not in ("success", "fail"):
                raise ValueError("Invalid upload response")
            if res["status"] == "success":
                records = res.get("data")
                if not isinstance(records, list) or len(records) != len(self.uploadData):
                    raise ValueError("Incomplete upload response")
                for pending, record in zip(self.uploadData, records):
                    if not isinstance(record, dict):
                        raise ValueError("Invalid upload result")
                    if pending["type"] == "replay":
                        required = {"result"} if record.get("result") == "fail" else {"result", "shortID", "num", "scoreRank"}
                    else:
                        required = {"scoreStatus", "scoreAdd"} if record.get("scoreStatus") == "success" else {"scoreStatus"}
                    if not required.issubset(record):
                        raise ValueError("Incomplete upload result")
        except (OSError, ValueError, http.client.HTTPException):
            self.setNotice({"t1": "上传数据失败。", "c1": "#ff0000",
                            "t2": "待上传记录已保留，请稍后重试。", "c2": "#000000"})
            return

        # print("[res]", res)

        # 解析返回的数据

        if res["status"] == "fail":
            self.setNotice({"t1": "上传数据失败。", "c1": "#ff0000",
                            "t2": "待上传记录已保留，请稍后重试。", "c2": "#000000"})
            return
        else:
            for i in range(len(self.uploadData)):
                if self.uploadData[i]["type"] == "replay":
                    # 复盘. 需要更新复盘编号.
                    if res["data"][i]["result"] != "fail":
                        self.uploadData[i]["anchor"]["overall"]["shortID"] = res["data"][i]["shortID"]
                        self.uploadData[i]["anchor"]["overall"]["numReplays"] = res["data"][i]["num"]
                        self.uploadData[i]["anchor"]["overall"]["scoreRank"] = res["data"][i]["scoreRank"]
                    else:
                        self.uploadData[i]["anchor"]["overall"]["shortID"] = "数据保存出错"
                elif self.uploadData[i]["type"] == "battle":
                    self.setNotice({"t2": "战斗记录已提交。", "c2": "#14695f"})

        # 清空上传数据
        self.uploadData = []


if __name__ == "__main__":
    if "--release-smoke-test" in sys.argv:
        from release.SmokeTest import main
        main()
    elif "--validate-desktop" in sys.argv:
        from tools.ValidateDesktop import main
        main()
    elif sys.argv[1:2] == ["--preview-update"]:
        from tools.PreviewUpdate import main
        raise SystemExit(main(sys.argv[2:]))
    else:
        from window.QtDesktop import run
        raise SystemExit(run(upload_replays="--preview-replay" not in sys.argv,
                             offline_preview="--offline-preview" in sys.argv))
