"""TAC terminal UI: pick a host, check it, open an interactive SSH session.

Keys: Enter = 접속 점검, t = 터미널 접속, r = 새로고침, q = 종료.
The interactive session is plain OpenSSH run in this terminal while the UI
is suspended, so password prompts and host key warnings reach the user.
"""
from __future__ import annotations

import subprocess

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static

from tac.core import ssh
from tac.core.ssh import Target
from tac.core.store import Store
from tac.web.app import data_dir


class TacApp(App):
    TITLE = "TAC · Terminal Access Center"
    CSS = """
    Screen { background: $surface; }
    #help { padding: 0 1; color: $text-muted; }
    #result { height: auto; padding: 1 2; border: round $primary; margin: 1 1; }
    DataTable { height: 1fr; margin: 0 1; }
    """
    BINDINGS = [Binding("enter", "check", "접속 점검"), Binding("t", "terminal", "터미널 접속"),
                Binding("r", "refresh", "새로고침"), Binding("q", "quit", "종료")]

    def __init__(self, data=None):
        super().__init__()
        self.data = data or data_dir()
        self.store = Store(self.data / "tac.sqlite3")
        self.known = self.data / "known_hosts"

    def compose(self) -> ComposeResult:
        yield Header()
        yield Static("대상을 고르고 Enter로 점검, t로 접속합니다. 대상 등록과 호스트 키 확인은 웹 콘솔에서 합니다.", id="help")
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static("", id="result")
        yield Footer()

    def on_mount(self):
        table = self.query_one(DataTable)
        table.add_columns("이름", "접속 정보", "호스트 키", "최근 점검")
        self.action_refresh()

    def action_refresh(self):
        table = self.query_one(DataTable)
        table.clear()
        for h in self.store.hosts():
            t = Target(h["host"], h["port"], h["user"], h["key"])
            keys = "등록" if ssh.known(self.known, t) else "미등록"
            last = ssh.OUTCOMES[h["last_outcome"]][0] if h["last_outcome"] else "미점검"
            table.add_row(h["name"], t.label, keys, last, key=str(h["id"]))
        if not table.row_count:
            self.query_one("#result", Static).update("등록된 대상이 없습니다. ./run.sh 로 웹 콘솔을 열어 등록하세요.")

    def selected(self):
        table = self.query_one(DataTable)
        if not table.row_count:
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        return self.store.host(int(key))

    def action_check(self):
        h = self.selected()
        if not h:
            return
        t = Target(h["host"], h["port"], h["user"], h["key"])
        res = ssh.check(t, self.known)
        self.store.add_check(h["id"], res.outcome, res.seconds, res.stderr)
        self.store.log("접속 점검(TUI)", h["name"], ssh.display(res.argv), res.outcome, res.seconds, res.stderr)
        title, text = ssh.OUTCOMES[res.outcome]
        self.query_one("#result", Static).update(f"[b]{title}[/b] · {res.seconds:.2f}초\n{text}\n\n$ {ssh.display(res.argv)}")
        self.action_refresh()

    def action_terminal(self):
        h = self.selected()
        if not h:
            return
        t = Target(h["host"], h["port"], h["user"], h["key"])
        if not ssh.known(self.known, t):
            self.query_one("#result", Static).update("호스트 키가 등록되지 않았습니다. 웹 콘솔에서 지문을 확인해 등록하세요.")
            return
        argv = ssh.ssh_argv(t, self.known, batch=False)
        with self.suspend():
            print(f"$ {ssh.display(argv)}\n원격 셸을 마치려면 exit 를 입력하세요.\n")
            code = subprocess.run(argv, check=False).returncode
        self.store.log("터미널 접속(TUI)", h["name"], ssh.display(argv), "ok" if code == 0 else f"exit {code}")
        self.query_one("#result", Static).update(f"접속을 마쳤습니다. 종료 코드 {code}")


def main():
    TacApp().run()


if __name__ == "__main__":
    main()
