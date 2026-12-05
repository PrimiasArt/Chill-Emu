"""Windows DPAPI Credential Vault & Live 2FA TOTP Manager Dialog."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from chill_emu.backend.credential_vault import CredentialVault, VaultAccount, generate_totp
from chill_emu.ui.icons import svg_icon


class CredentialVaultDialog(QDialog):
    """Manage DPAPI-encrypted Google / Game accounts and preview live 6-digit TOTP 2FA codes."""

    def __init__(self, vault: CredentialVault, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.vault = vault
        self._current_id: Optional[str] = None

        self.setWindowTitle("Chill Emu — Hộp khóa Tài khoản & 2FA (Windows DPAPI)")
        self.resize(700, 430)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        banner = QLabel(
            "🔒 <b>Bảo mật DPAPI:</b> Email, Mật khẩu và Khóa 2FA được mã hóa gắn chặt với tài khoản Windows của bạn. "
            "Không lưu văn bản rõ trên ổ cứng."
        )
        banner.setWordWrap(True)
        banner.setStyleSheet(
            "background-color: #101e33; border: 1px solid #0284c7; border-radius: 8px; "
            "padding: 7px 10px; color: #cbd5e1; font-size: 12px;"
        )
        root.addWidget(banner)

        split = QHBoxLayout()
        split.setSpacing(14)
        root.addLayout(split, 1)

        # Left column: Saved accounts list
        left_col = QVBoxLayout()
        left_col.setSpacing(6)
        left_col.addWidget(QLabel("<b>Danh sách Tài khoản</b>"))

        self.list_widget = QListWidget()
        self.list_widget.currentItemChanged.connect(self._on_selection_changed)
        left_col.addWidget(self.list_widget, 1)

        left_btns = QHBoxLayout()
        btn_new = QPushButton(" Thêm mới")
        btn_new.setIcon(svg_icon("plus", "#ffffff", "#ffffff", size=13))
        btn_new.setObjectName("PrimaryBtn")
        btn_new.clicked.connect(self._new_account)
        btn_del = QPushButton(" Xóa")
        btn_del.setIcon(svg_icon("trash", "#fee2e2", "#ffffff", size=13))
        btn_del.setObjectName("DangerBtn")
        btn_del.clicked.connect(self._delete_current)
        left_btns.addWidget(btn_new, 1)
        left_btns.addWidget(btn_del)
        left_col.addLayout(left_btns)
        split.addLayout(left_col, 4)

        # Right column: Account details & live TOTP preview
        right_col = QVBoxLayout()
        grp = QGroupBox("Thông tin Điền nhanh & Xác thực 2 bước (TOTP)")
        form = QFormLayout(grp)
        form.setSpacing(9)

        self.inp_label = QLineEdit()
        self.inp_label.setPlaceholderText("Ví dụ: Google Chính, Acc Clone #1, HoYoverse...")
        form.addRow("Nhãn hiển thị:", self.inp_label)

        self.inp_user = QLineEdit()
        self.inp_user.setPlaceholderText("example@gmail.com hoặc tên đăng nhập")
        form.addRow("Email / Tài khoản:", self.inp_user)

        pw_row = QHBoxLayout()
        self.inp_pass = QLineEdit()
        self.inp_pass.setEchoMode(QLineEdit.EchoMode.Password)
        self.inp_pass.setPlaceholderText("Mật khẩu đăng nhập")
        self.btn_show_pw = QPushButton("Hiện")
        self.btn_show_pw.setCheckable(True)
        self.btn_show_pw.setFixedWidth(56)
        self.btn_show_pw.toggled.connect(
            lambda on: (
                self.inp_pass.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password),
                self.btn_show_pw.setText("Ẩn" if on else "Hiện"),
            )
        )
        pw_row.addWidget(self.inp_pass, 1)
        pw_row.addWidget(self.btn_show_pw)
        form.addRow("Mật khẩu:", pw_row)

        self.inp_totp = QLineEdit()
        self.inp_totp.setPlaceholderText("Mã Base32 Google Authenticator (tùy chọn, ví dụ: JBSWY3DPEHPK3PXP)")
        self.inp_totp.textChanged.connect(self._refresh_totp_preview)
        form.addRow("Khóa 2FA TOTP:", self.inp_totp)

        totp_box = QHBoxLayout()
        self.lbl_totp_live = QLabel("Chưa cài khóa 2FA")
        self.lbl_totp_live.setStyleSheet(
            "background-color: #0b1322; border: 1px solid #243552; border-radius: 6px; "
            "padding: 5px 10px; color: #38bdf8; font-weight: 800; font-size: 13px;"
        )
        self.btn_copy_totp = QPushButton("Sao chép 2FA")
        self.btn_copy_totp.clicked.connect(self._copy_live_totp)
        totp_box.addWidget(self.lbl_totp_live, 1)
        totp_box.addWidget(self.btn_copy_totp)
        form.addRow("Mã 2FA hiện tại:", totp_box)

        btn_save = QPushButton("Lưu tài khoản vào Hộp khóa")
        btn_save.setObjectName("PrimaryBtn")
        btn_save.clicked.connect(self._save_current)
        form.addRow("", btn_save)

        right_col.addWidget(grp)
        right_col.addStretch(1)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        btn_done = QPushButton("Đóng")
        btn_done.clicked.connect(self.accept)
        close_row.addWidget(btn_done)
        right_col.addLayout(close_row)
        split.addLayout(right_col, 6)

        self._totp_timer = QTimer(self)
        self._totp_timer.setInterval(1000)
        self._totp_timer.timeout.connect(self._refresh_totp_preview)
        self._totp_timer.start()

        self._populate_list()
        if not self.vault.accounts:
            self._new_account()

    def _populate_list(self, select_id: Optional[str] = None) -> None:
        self.list_widget.blockSignals(True)
        self.list_widget.clear()
        sel_row = 0
        for idx, acc in enumerate(self.vault.accounts):
            badge = " [2FA]" if acc.has_totp else ""
            sub = f" — {acc.username}" if acc.username else ""
            item = QListWidgetItem(f"{acc.label}{badge}{sub}")
            item.setData(Qt.ItemDataRole.UserRole, acc.id)
            self.list_widget.addItem(item)
            if select_id and acc.id == select_id:
                sel_row = idx
        self.list_widget.blockSignals(False)
        if self.vault.accounts:
            self.list_widget.setCurrentRow(sel_row)
            self._load_into_form(self.vault.accounts[sel_row])

    def _load_into_form(self, acc: VaultAccount) -> None:
        self._current_id = acc.id
        self.inp_label.setText(acc.label)
        self.inp_user.setText(acc.username)
        self.inp_pass.setText(acc.password)
        self.inp_totp.setText(acc.totp_secret)
        self._refresh_totp_preview()

    def _on_selection_changed(self, current: Optional[QListWidgetItem], _prev) -> None:
        if not current:
            return
        aid = current.data(Qt.ItemDataRole.UserRole)
        for acc in self.vault.accounts:
            if acc.id == aid:
                self._load_into_form(acc)
                break

    def _new_account(self) -> None:
        fresh = VaultAccount(label=f"Tài khoản #{len(self.vault.accounts) + 1}")
        self._current_id = fresh.id
        self.list_widget.clearSelection()
        self.inp_label.setText(fresh.label)
        self.inp_user.clear()
        self.inp_pass.clear()
        self.inp_totp.clear()
        self.inp_label.setFocus()
        self._refresh_totp_preview()

    def _save_current(self) -> None:
        lbl = self.inp_label.text().strip() or "Tài khoản"
        totp_raw = self.inp_totp.text().strip()
        if totp_raw:
            try:
                generate_totp(totp_raw)
            except Exception:
                QMessageBox.warning(
                    self,
                    "Khóa 2FA không hợp lệ",
                    "Mã bí mật 2FA TOTP phải là chuỗi Base32 chuẩn (A-Z và 2-7) từ Google Authenticator.",
                )
                return

        acc = VaultAccount(
            id=self._current_id or VaultAccount().id,
            label=lbl,
            username=self.inp_user.text().strip(),
            password=self.inp_pass.text(),
            totp_secret=totp_raw,
        )
        self.vault.upsert(acc)
        self._populate_list(select_id=acc.id)

    def _delete_current(self) -> None:
        if not self._current_id:
            return
        self.vault.delete(self._current_id)
        self._current_id = None
        if self.vault.accounts:
            self._populate_list(select_id=self.vault.accounts[0].id)
        else:
            self._populate_list()
            self._new_account()

    def _refresh_totp_preview(self) -> None:
        raw = self.inp_totp.text().strip()
        if not raw:
            self.lbl_totp_live.setText("Chưa cài khóa 2FA")
            self.btn_copy_totp.setEnabled(False)
            return
        try:
            code, rem = generate_totp(raw)
            self.lbl_totp_live.setText(f"{code[:3]} {code[3:]}   •   còn {rem}s")
            self.btn_copy_totp.setEnabled(True)
        except Exception:
            self.lbl_totp_live.setText("Khóa Base32 chưa hợp lệ")
            self.btn_copy_totp.setEnabled(False)

    def _copy_live_totp(self) -> None:
        raw = self.inp_totp.text().strip()
        if not raw:
            return
        try:
            code, _ = generate_totp(raw)
            QApplication.clipboard().setText(code)
        except Exception:
            pass

    def done(self, result: int) -> None:
        self._totp_timer.stop()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._totp_timer.stop()
        super().closeEvent(event)
