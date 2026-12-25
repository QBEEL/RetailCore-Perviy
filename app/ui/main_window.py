"""Главное окно: боковая навигация, горячие клавиши, уведомления."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QGuiApplication, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QSystemTrayIcon,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .. import APP_TITLE, __version__
from ..core import changelog, mail
from ..core.settings import AppSettings
from ..core.vpn import VpnManager
from . import icons
from .tasks import run_task
from .catalog_page import CatalogPage
from .claims_page import ClaimsPage
from .claims_watch import ClaimsWatcher, NavBadge, describe
from .history_page import HistoryPage
from .labels_page import LabelsPage
from .marking_page import MarkingPage
from .match_page import MatchPage
from .notes_page import NotesPage
from .order_page import OrderPage
from .payments_page import PaymentsPage
from .profile_page import ProfilePage
from .price_page import PricePage
from .reports_page import ReportsPage
from .settings_page import SettingsPage
from .tray import AppTray
from ..core.payments import data as payments_data
from ..core.payments import transport
from .admin_page import AdminPage
from .suppliers_page import SuppliersPage
from .pages import PAGES, index_of
from .theme import Metrics, Palette
from .update_check import UpdateChecker
from .widgets.base_toggle import BaseToggle
from .widgets.common import fade_in
from .widgets.toast import ToastKind, ToastManager
from .widgets.update_dialog import UpdateDialog

# Номера страниц в стопке — по порядку PAGES. Считаются по коду, а не пишутся
# числами: новый раздел в середине списка иначе тихо сдвинул бы половину из них.
PAGE_PAYMENTS = index_of("payments")
PAGE_SUPPLIERS = index_of("suppliers")
PAGE_CLAIMS = index_of("claims")
PAGE_MARKING = index_of("marking")
PAGE_REPORTS = index_of("reports")
PAGE_ADMIN = index_of("admin")
PAGE_MATCH = index_of("match")
# Личный кабинет добавлен после списка, а не внутрь него: вставка в середину
# сдвинула бы все номера страниц и сочетания клавиш, к которым люди привыкли.
PAGE_PROFILE = len(PAGES)

# Разделы, которым нужен сервер. Без него они не показывают ничего полезного,
# а половина их кнопок ответила бы ошибкой на первое же нажатие. Маркировки
# здесь нет: она ходит в «Честный ЗНАК» напрямую и своей базой, а разбор кодов
# работает и вовсе без сети.
SERVER_PAGES = (PAGE_PAYMENTS, PAGE_SUPPLIERS, PAGE_CLAIMS, PAGE_REPORTS, PAGE_ADMIN)

# Наименьший размер окна при развёрнутом меню; свёрнутое отдаёт окну свою ширину.
MIN_WINDOW_WIDTH = 1120
MIN_WINDOW_HEIGHT = 700


def _scrollable(page: QWidget) -> QScrollArea:
    """Страница в прокручиваемой области.

    Без неё в невысоком окне (ноутбук 1366×768) карточки сжимаются ниже своего
    минимума и содержимое налезает друг на друга. Когда места хватает, область
    растягивает страницу и полосы прокрутки не появляются.
    """
    area = QScrollArea()
    area.setWidget(page)
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
    area.setStyleSheet(
        "QScrollArea { background: transparent; border: none; }"
        " QScrollArea > QWidget > QWidget { background: transparent; }")
    return area


def _page_of(widget: QWidget | None) -> QWidget | None:
    return widget.widget() if isinstance(widget, QScrollArea) else widget


class MainWindow(QMainWindow):
    def __init__(self, settings: AppSettings, offline: bool = False,
                 vpn: VpnManager | None = None, *, start_in_tray: bool = False) -> None:
        super().__init__()
        self.settings = settings
        self._background_start = start_in_tray
        # Ящик нужен полям выбора файла и кнопкам «Отправить письмом» в
        # глубине разделов: они берут его отсюда, а не по цепочке параметров.
        mail.config.bind(settings)
        self.vpn = vpn
        # Запуск без сервера: вход был раньше и льготный срок ещё не вышел.
        # Работа с файлами продолжается, разделы общей базы закрыты.
        self.offline = offline
        # Выбранная в прошлый раз база — до того, как страницы прочитают
        # оплаты: иначе первое чтение ушло бы не туда, куда человек оставил.
        # Права проверяются здесь же: настройку могли принести с чужой машины,
        # а не администратору выгружать потом нечем — он остался бы со своими
        # оплатами наедине и без переключателя, которым это видно.
        payments_data.set_local_only(
            settings.payment_local_base and transport.session.is_admin)
        self._api_version = ""
        self._api_version_source: tuple[str, str, bool] | None = None
        self._api_version_gen = 0
        self._api_version_inflight = False
        self._version_label: QLabel | None = None
        self.setWindowTitle(APP_TITLE)
        self.setWindowIcon(icons.app_icon())

        root = QWidget(self)
        root.setObjectName("Root")
        layout = QHBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.pages = QStackedWidget(root)
        self.match_page = MatchPage(settings, self.notify, self.pages)
        self.order_page = OrderPage(settings, self.notify, self.pages, self.plan_payment)
        self.price_page = PricePage(
            settings, self.notify, self.pages, self.show_supplier, self.plan_payment)
        self.payments_page = PaymentsPage(settings, self.notify, self.pages, self.show_supplier)
        self.suppliers_page = SuppliersPage(settings, self.notify, self.pages)
        self.claims_page = ClaimsPage(settings, self.notify, self.pages)
        self.marking_page = MarkingPage(settings, self.notify, self.pages)
        self.labels_page = LabelsPage(settings, self.notify, self.pages)
        self.notes_page = NotesPage(settings, self.notify, self.pages)
        self.reports_page = ReportsPage(settings, self.notify, self.pages)
        self.catalog_page = CatalogPage(settings, self.notify, self.pages)
        self.history_page = HistoryPage(settings, self.notify, self.pages)
        self.settings_page = SettingsPage(
            settings, self.notify, self.pages, self._check_updates_now, vpn,
            self._apply_tray_setting)
        self.settings_page.theme_changed.connect(self.payments_page.refresh_theme)
        self.admin_page = AdminPage(settings, self.notify, self.pages,
                                    self.payments_page.invalidate)
        self.profile_page = ProfilePage(settings, self.notify, self.pages,
                                        self.sign_out)
        for page in (self.match_page, self.order_page, self.price_page, self.payments_page,
                     self.suppliers_page, self.claims_page, self.marking_page, self.labels_page,
                     self.notes_page, self.reports_page,
                     self.catalog_page, self.history_page, self.settings_page,
                     self.admin_page, self.profile_page):
            self.pages.addWidget(_scrollable(page))

        layout.addWidget(self._sidebar(root))
        layout.addWidget(self.pages, 1)
        self.setCentralWidget(root)

        self.toasts = ToastManager(self)
        self.claims_watcher = ClaimsWatcher(self)
        self.claims_watcher.unseen_changed.connect(self._claims_badge.set_count)
        self.claims_watcher.unseen_changed.connect(self.claims_page.set_pending)
        self.claims_watcher.arrived.connect(self._claims_arrived)
        self.claims_page.inbox_changed.connect(self.claims_watcher.poll)
        self._claims_watching = False
        # Временный значок для одного системного уведомления, когда постоянного нет.
        self._notice_tray: QSystemTrayIcon | None = None
        # Постоянный значок: окно прячется сюда вместо закрытия. Выйти из
        # программы по-настоящему — только через `quit_application`.
        self.tray: AppTray | None = None
        self._quitting = False
        if session_manager := QGuiApplication.instance():
            # Windows завершает сеанс, закрывая окна: отказ из closeEvent
            # повис бы окном «программа мешает выключению».
            session_manager.commitDataRequest.connect(self._session_ending)
        self.match_page.busy_changed.connect(self._set_busy)
        self._build_status_bar()
        self._build_actions()
        self._restore_geometry()
        self._lock_server_pages()
        self._sync_page_access()
        self.match_page.restore()
        self.pages.currentChanged.connect(self._on_page_changed)
        if self.offline:
            QTimer.singleShot(600, lambda: self.notify(
                "Сервер недоступен. Сопоставление, заказ и переоценка работают; "
                "оплаты, поставщики и отчётность откроются после входа.",
                ToastKind.WARNING))

        self.update_checker = UpdateChecker(self)
        self.update_dialog = UpdateDialog(settings, self.update_checker, self)
        if vpn is not None and vpn.supported:
            self._watch_vpn(vpn)
        self._apply_tray_setting()
        self._background_start = bool(self._background_start and self.tray and self.tray.visible)
        if not self._background_start:
            self._schedule_startup_notices()

    def _format_version_text(self, api_version: str = "") -> str:
        resolved = (api_version or "").strip() or "—"
        return f"версия {__version__} · API {resolved}"

    def _set_api_version(self, api_version: str) -> None:
        self._api_version = (api_version or "").strip()
        text = self._format_version_text(self._api_version)
        if self._version_label is not None:
            self._version_label.setText(text)
            self._version_label.setToolTip(text)
        if hasattr(self, "_collapse_button") and self._collapse_button is not None:
            self._collapse_button.setToolTip(f"{APP_TITLE} ({text})")

    def _current_api_version_source(self) -> tuple[str, str, bool]:
        base_url = (
            ((transport.session.base_url or "").strip() if transport.session.active else "")
            or (getattr(self.settings, "payment_server", "") or "").strip()
        ).rstrip("/")
        token = (getattr(transport.session, "token", "") or "").strip()
        return (base_url, token, bool(self.offline))

    def _refresh_api_version(self, *, force: bool = False) -> None:
        source = self._current_api_version_source()
        source_changed = source != self._api_version_source
        if source_changed:
            self._api_version_source = source
            self._api_version_gen += 1
            self._api_version_inflight = False
            self._set_api_version("")
        elif not force:
            return
        else:
            self._api_version_gen += 1

        base_url, _token, is_offline = source
        if is_offline or not base_url:
            self._api_version_inflight = False
            self._set_api_version("")
            return

        req_gen = self._api_version_gen
        req_source = source
        self._api_version_inflight = True

        def _on_done(resolved: str) -> None:
            if req_gen != self._api_version_gen or req_source != self._current_api_version_source():
                return
            self._api_version_inflight = False
            self._set_api_version(resolved if isinstance(resolved, str) else "")

        def _on_error(_msg: str) -> None:
            if req_gen != self._api_version_gen or req_source != self._current_api_version_source():
                return
            self._api_version_inflight = False
            self._set_api_version("")

        run_task(
            lambda: transport.fetch_api_version(base_url),
            on_result=_on_done,
            on_error=_on_error,
        )

    def _watch_vpn(self, vpn: VpnManager) -> None:
        """Следит за туннелем: упавший sing-box нужно заметить сразу.

        Пока он не замечен, в реестре прописан адрес, по которому никто не
        слушает, и у человека не открывается ни один сайт.
        """
        if vpn.last_error:
            QTimer.singleShot(1000, lambda: self.notify(
                f"Туннель не включился: {vpn.last_error}", ToastKind.WARNING))
        self._vpn_timer = QTimer(self)
        self._vpn_timer.setInterval(5000)
        self._vpn_timer.timeout.connect(self._check_vpn)
        self._vpn_timer.start()

    def _check_vpn(self) -> None:
        if self.vpn is None or not (problem := self.vpn.poll()):
            return
        self.notify(f"{problem} Системный прокси снят.", ToastKind.WARNING)
        self.settings_page.refresh_vpn()

    def _schedule_startup_notices(self) -> None:
        QTimer.singleShot(800, self._show_whats_new)
        if self.settings.update_check_auto:
            QTimer.singleShot(2000, self.update_dialog.run_silent)

    def _show_whats_new(self) -> None:
        """После обновления — список изменений новой версии, один раз.

        Окно обновления рисует ещё старая версия, и что оно покажет, от новой
        не зависит. Поэтому новая версия рассказывает о себе сама.
        """
        seen = self.settings.seen_version
        if seen == __version__:
            return
        self.settings.seen_version = __version__
        self.settings.save()
        if changelog.is_upgrade(seen, __version__) and (lines := changelog.bundled(__version__)):
            self.update_dialog.show_whats_new(__version__, lines)

    # --- навигация ------------------------------------------------------------

    def _sidebar(self, parent: QWidget) -> QWidget:
        bar = QWidget(parent)
        bar.setObjectName("Sidebar")
        self._bar = bar
        self._bar_layout = layout = QVBoxLayout(bar)
        layout.setSpacing(4)

        # Шапка: название с версией и кнопка сворачивания. Свёрнутое меню — это
        # колонка иконок, и от шапки в ней остаётся одна кнопка.
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 8)
        header.setSpacing(0)
        self._brand_box = QWidget(bar)
        brand_layout = QVBoxLayout(self._brand_box)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.setSpacing(0)
        brand = QLabel(APP_TITLE, self._brand_box)
        brand.setObjectName("Brand")
        brand.setContentsMargins(8, 0, 0, 0)
        brand_layout.addWidget(brand)
        version = QLabel(self._format_version_text(self._api_version), self._brand_box)
        version.setObjectName("BrandSub")
        version.setTextFormat(Qt.TextFormat.PlainText)
        version.setContentsMargins(8, 0, 0, 0)
        self._version_label = version
        brand_layout.addWidget(version)
        header.addWidget(self._brand_box, 1)
        self._collapse_button = QToolButton(bar)
        self._collapse_button.setObjectName("SidebarToggle")
        self._collapse_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._collapse_button.clicked.connect(self.toggle_sidebar)
        header.addWidget(self._collapse_button)
        layout.addLayout(header)

        # Какая база в работе. Видно всегда, потому что перепутать их дорого:
        # оплаты, заведённые «не там», обнаруживаются только когда их
        # хватились. Переключатель — администратору, остальные работают в
        # общей базе всегда, и выбирать им не из чего.
        self._base_row = QWidget(bar)
        base_row_layout = QHBoxLayout(self._base_row)
        base_row_layout.setContentsMargins(0, 0, 0, 12)
        base_row_layout.setSpacing(6)

        self._base_toggle = BaseToggle(self._base_row)
        self._base_toggle.setToolTip(
            "Какая база в работе — общая на сервере или локальная на этом компьютере")
        self._base_toggle.toggled.connect(self.set_local_base)
        base_row_layout.addWidget(self._base_toggle, 1)

        self._base_badge = QLabel("ЛОК", self._base_row)
        self._base_badge.setObjectName("BaseBadge")
        self._base_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._base_badge.setToolTip(
            "Работа идёт в локальной базе этого компьютера. Раскройте меню (Ctrl+B), "
            "чтобы переключить базу или выгрузить оплаты на сервер")
        base_row_layout.addWidget(self._base_badge, 1)

        self._upload_button = QToolButton(self._base_row)
        self._upload_button.setObjectName("BaseUploadButton")
        self._upload_button.setIcon(icons.icon("export"))
        self._upload_button.setToolTip("Выгрузить локальные оплаты на сервер…")
        self._upload_button.clicked.connect(self.upload_local_base)
        self._upload_button.setVisible(False)
        base_row_layout.addWidget(self._upload_button)

        layout.addWidget(self._base_row)
        self._sync_base_button(animate=False)

        self._nav_group = QButtonGroup(bar)
        self._nav_group.setExclusive(True)
        icon_size = QSize(Metrics.NAV_ICON_SIZE, Metrics.NAV_ICON_SIZE)
        for index, page in enumerate(PAGES):
            button = QPushButton("", bar)
            button.setObjectName("NavButton")
            button.setCheckable(True)
            button.setChecked(index == 0)
            button.setIcon(icons.navigation_icon(page.icon))
            button.setIconSize(icon_size)
            button.setToolTip(f"{page.title} ({page.shortcut})")
            button.clicked.connect(lambda _=False, i=index: self.show_page(i))
            self._nav_group.addButton(button, index)
            layout.addWidget(button)
            if index == PAGE_CLAIMS:
                # Цифра непрочитанных заявок: в свёрнутом меню подписи нет, и
                # она единственное, что говорит, что в разделе есть что открыть.
                self._claims_badge = NavBadge(button)
            if index == PAGE_ADMIN:
                # Раздел появляется, только когда в общую базу вошёл
                # администратор. Показывать кнопку, которая ответит «нет прав»,
                # незачем — это не подсказка, а помеха.
                self._admin_button = button
                button.setVisible(False)

        layout.addStretch(1)

        # Личный кабинет — внизу, отдельно от разделов работы: это не ещё одна
        # задача, а «кто я здесь». Подпись показывает имя вошедшего, потому что
        # база общая и перепутать учётку легко.
        self._profile_button = QPushButton("", bar)
        self._profile_button.setObjectName("NavButton")
        self._profile_button.setCheckable(True)
        self._profile_button.setIcon(icons.navigation_icon("profile"))
        self._profile_button.setIconSize(icon_size)
        self._profile_button.setToolTip("Личный кабинет (Ctrl+P)")
        self._profile_button.clicked.connect(lambda: self.show_page(PAGE_PROFILE))
        self._nav_group.addButton(self._profile_button, PAGE_PROFILE)
        layout.addWidget(self._profile_button)

        self._hint = QLabel("F5 — сопоставить\nCtrl+S — сохранить\nCtrl+F — поиск", bar)
        self._hint.setObjectName("BrandSub")
        self._hint.setContentsMargins(8, 0, 0, 0)
        layout.addWidget(self._hint)

        self._sync_profile_button()
        self._apply_sidebar()
        return bar

    # --- сворачивание меню ----------------------------------------------------

    def toggle_sidebar(self) -> None:
        """Сворачивает меню до иконок и раскрывает обратно. Выбор запоминается."""
        self.settings.sidebar_collapsed = not self.settings.sidebar_collapsed
        self.settings.save()
        self._apply_sidebar()

    def _apply_sidebar(self) -> None:
        """Подгоняет меню под выбранный вид: подписи, ширину, шапку, подсказки."""
        collapsed = self.settings.sidebar_collapsed
        bar = self._bar
        bar.setFixedWidth(
            Metrics.SIDEBAR_COLLAPSED_WIDTH if collapsed else Metrics.SIDEBAR_WIDTH)
        side = 8 if collapsed else 12
        self._bar_layout.setContentsMargins(side, 18, side, 14)
        bar.setProperty("collapsed", collapsed)
        # Без перерисовки стиля свойство в таблице стилей не подхватывается.
        bar.style().unpolish(bar)
        bar.style().polish(bar)

        self._brand_box.setVisible(not collapsed)
        self._hint.setVisible(not collapsed)
        self._collapse_button.setIcon(icons.icon("chevron" if collapsed else "chevron-left"))
        self._collapse_button.setToolTip(
            "Развернуть меню (Ctrl+B)" if collapsed else "Свернуть меню (Ctrl+B)")
        for index, page in enumerate(PAGES):
            if button := self._nav_group.button(index):
                button.setText("" if collapsed else f" {page.title}")
        self._sync_profile_button()
        self._sync_base_button(animate=False)
        # Окно в свёрнутом режиме можно сделать уже: освободившуюся ширину
        # люди и сворачивают ради неё, а на экране 1366 при масштабе 125%
        # прежний минимум в окно не помещался.
        freed = Metrics.SIDEBAR_WIDTH - Metrics.SIDEBAR_COLLAPSED_WIDTH
        self.setMinimumSize(MIN_WINDOW_WIDTH - (freed if collapsed else 0), MIN_WINDOW_HEIGHT)

    def _sync_base_button(self, animate: bool = True) -> None:
        """Положение переключателя базы. Не администратору его показывать не за чем."""
        allowed = transport.session.active and transport.session.is_admin
        self._base_row.setVisible(allowed)
        if not allowed:
            return
        local = payments_data.local_only()
        collapsed = self.settings.sidebar_collapsed
        # В узкой колонке переключатель не помещается: остаётся метка «ЛОК», и
        # только пока база локальная — общая и так подразумевается.
        self._base_toggle.setVisible(not collapsed)
        self._base_badge.setVisible(collapsed and local)
        self._base_row.setVisible(not collapsed or local)
        self._base_toggle.set_local(local, animate=animate)
        was_visible = self._upload_button.isVisible()
        self._upload_button.setVisible(local and not collapsed)
        if animate and local and not collapsed and not was_visible:
            fade_in(self._upload_button)

    def set_local_base(self, local: bool) -> None:
        """Переключает источник оплат и перечитывает то, что уже показано."""
        if local == payments_data.local_only():
            return
        payments_data.set_local_only(local)
        self.settings.payment_local_base = local
        self.settings.save()
        self._sync_base_button()
        self.payments_page.reload()
        self.notify(
            "Оплаты идут в локальную базу этого компьютера. Выгрузить их в "
            "общую можно кнопкой рядом с переключателем." if local else
            "Оплаты снова читаются и пишутся в общую базу отдела.",
            ToastKind.WARNING if local else ToastKind.SUCCESS)

    def upload_local_base(self) -> None:
        """Отправляет локальную базу в общую — с отчётом до записи."""
        from .widgets.sync_dialog import SyncDialog

        dialog = SyncDialog(parent=self)
        dialog.uploaded.connect(self._after_upload)
        dialog.exec()

    def _after_upload(self, report) -> None:  # type: ignore[no-untyped-def]
        self.notify(f"Выгрузка завершена: {report.summary}", ToastKind.SUCCESS)
        self.payments_page.reload()

    def _sync_profile_button(self) -> None:
        name = transport.session.full_name or transport.session.login
        label = name or "Без сервера"
        collapsed = self.settings.sidebar_collapsed
        self._profile_button.setText("" if collapsed else f" {label}")
        # В свёрнутом меню имя не видно, а учётку на общей базе перепутать легко.
        self._profile_button.setToolTip(
            f"Личный кабинет: {label} (Ctrl+P)" if collapsed else "Личный кабинет (Ctrl+P)")
        self._set_api_version(self._api_version)
        self._refresh_api_version()

    def _lock_server_pages(self) -> None:
        """Гасит разделы общей базы, когда работаем без сервера.

        Кнопка остаётся видимой, но нажатие ничего не даёт: убрать её совсем —
        значит заставить человека гадать, куда делись оплаты, и решить, что
        программа сломалась.
        """
        if not self.offline:
            return
        for index in SERVER_PAGES:
            if button := self._nav_group.button(index):
                button.setEnabled(False)
                button.setToolTip("Недоступно без связи с сервером")

    def sign_out(self) -> None:
        """Выход из учётной записи. Работать без входа нельзя — окно закрывается."""
        from .widgets.login_dialog import sign_out as forget_session

        forget_session()
        self.quit_application()

    def _sync_admin_access(self) -> None:
        """Показывает раздел администрирования, если вошёл администратор."""
        allowed = transport.session.active and transport.session.is_admin
        self._admin_button.setVisible(allowed)
        self._sync_profile_button()
        self._sync_base_button()
        self._sync_page_access()
        if not allowed and self.pages.currentIndex() == PAGE_ADMIN:
            # Вышли из общей базы, стоя на этом разделе: оставлять открытой
            # страницу, которой больше нет в меню, нельзя.
            self._open(self._first_open_page())

    def _sync_page_access(self) -> None:
        """Убирает из меню разделы, закрытые администратором этой учётке."""
        for index, page in enumerate(PAGES):
            if not page.managed:
                continue
            if button := self._nav_group.button(index):
                button.setVisible(transport.session.may_open(page.code))
        self.reports_page.apply_access()
        self._sync_claims_watch()
        if not self._page_allowed(self.pages.currentIndex()):
            # Без уведомления: при запуске человек ничего не нажимал, а
            # объяснять закрытый раздел тому, кто его и не открывал, незачем.
            self._open(self._first_open_page())

    def _page_allowed(self, index: int) -> bool:
        if index >= len(PAGES):
            # Личный кабинет: туда ходят менять пароль и выходить из учётки, и
            # закрывать его нечем — он и есть выход из положения.
            return True
        page = PAGES[index]
        if index == PAGE_ADMIN:
            return transport.session.active and transport.session.is_admin
        return not page.managed or transport.session.may_open(page.code)

    def _first_open_page(self) -> int:
        """Куда отправить человека, когда открытая страница ему закрыта."""
        for index in range(len(PAGES)):
            if self._page_allowed(index):
                return index
        return PAGE_PROFILE

    def _sync_claims_watch(self) -> None:
        """Включает опрос заявок, когда он нужен, и выключает, когда нет.

        Нужен он вошедшему в общую базу, у кого раздел не закрыт: тому, кому
        Торг-2 закрыли, уведомления о нём — шум, а без сервера спрашивать некого.
        """
        wanted = (transport.session.active and not self.offline
                  and transport.session.may_open("claims"))
        if wanted and not self._claims_watching:
            self.claims_watcher.start()
        elif not wanted and self._claims_watching:
            self.claims_watcher.stop()
        self._claims_watching = wanted

    def _claims_arrived(self, items: list, unseen: int) -> None:
        """На человека поставили заявку: всплывашка в программе и, если окно не
        на виду, системное уведомление — иначе о ней узнают к вечеру."""
        text = describe(items, unseen)
        self.notify(text, ToastKind.WARNING)
        if not self.isActiveWindow():
            self._system_notice("Торг-2", text)

    def _system_notice(self, title: str, text: str) -> None:
        """Системное уведомление Windows.

        Есть постоянный значок в трее — уведомление идёт через него. Нет —
        значок живёт, пока оно на экране, и убирается: постоянный значок у
        программы, которой он не нужен, — лишний.
        """
        if self.tray is not None and self.tray.visible:
            self.tray.message(title, text)
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if self._notice_tray is not None:
            self._notice_tray.hide()
            self._notice_tray.deleteLater()
        tray = QSystemTrayIcon(icons.app_icon(), self)
        tray.messageClicked.connect(self._open_claims_from_notice)
        tray.show()
        tray.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 10_000)
        QTimer.singleShot(15_000, tray.hide)
        self._notice_tray = tray

    def _open_claims_from_notice(self) -> None:
        self.restore_window()
        self.show_page(PAGE_CLAIMS)

    # --- трей ------------------------------------------------------------------

    def _apply_tray_setting(self) -> None:
        """Включает или выключает значок по настройке; зовётся и из настроек."""
        can_hide_window = self.settings.tray_on_close or self._background_start
        wanted = (can_hide_window or self.settings.keep_tray_icon) and AppTray.available()
        if wanted and self.tray is None:
            self.tray = AppTray(self)
            self.tray.open_requested.connect(self.restore_window)
            self.tray.quit_requested.connect(self.quit_application)
            self.tray.message_clicked.connect(self._open_claims_from_notice)
        if self.tray is not None:
            if wanted:
                self.tray.show()
            else:
                self.tray.hide()
        # Пока окно можно спрятать, спрятанное окно — не «последнее закрытое».
        QApplication.setQuitOnLastWindowClosed(not (wanted and can_hide_window))

    def show_at_startup(self) -> None:
        if not self._background_start:
            self.show()

    def restore_window(self) -> None:
        """Показывает окно из трея или сворачивания и выводит его вперёд."""
        self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._background_start:
            self._background_start = False
            self._apply_tray_setting()
            self._schedule_startup_notices()

    def quit_application(self) -> None:
        """Настоящий выход: крестик окна его не вызывает, он только прячет окно."""
        self._quitting = True
        self.close()

    def _session_ending(self, *_args: object) -> None:
        self._quitting = True

    def _hides_to_tray(self) -> bool:
        return (not self._quitting and self.settings.tray_on_close
                and self.tray is not None and self.tray.visible)

    def show_page(self, index: int) -> bool:
        """Открывает раздел. Ложь — он закрыт, и переход не состоялся."""
        if not self._page_allowed(index):
            # Молчать здесь нельзя: человек нажал Ctrl+M, ничего не произошло,
            # и решит, что программа сломалась, а не что раздел ему закрыли.
            self.notify(f"Раздел «{PAGES[index].title}» закрыт администратором",
                        ToastKind.WARNING)
            return False
        self._open(index)
        return True

    def _open(self, index: int) -> None:
        self.pages.setCurrentIndex(index)
        if button := self._nav_group.button(index):
            button.setChecked(True)

    def show_supplier(self, supplier_id: int) -> None:
        """Открывает карточку поставщика — переход с цен или с оплат."""
        if not self.show_page(PAGE_SUPPLIERS):
            return
        self.suppliers_page.show_supplier(supplier_id)

    def plan_payment(
        self,
        *,
        recipient: str = "",
        supplier_id: int = 0,
        amount: float = 0.0,
        terms_days: int = 0,
        comment: str = "",
        origin: str = "manual",
        origin_ref: str = "",
    ) -> None:
        """Переход «заказ или переоценка → оплата».

        Открывает вкладку оплат и сразу карточку новой записи: поставщик,
        комментарий и дата, посчитанная по отсрочке. Ничего не сохраняется —
        решение остаётся за пользователем.
        """
        if not self.show_page(PAGE_PAYMENTS):
            return
        self.payments_page.restore()
        self.payments_page.plan_from_module(
            recipient=recipient,
            supplier_id=supplier_id,
            amount=amount,
            terms_days=terms_days,
            comment=comment,
            origin=origin,
            origin_ref=origin_ref,
        )

    def _on_page_changed(self, index: int) -> None:
        page = _page_of(self.pages.widget(index))
        fade_in(self.pages.currentWidget(), 180)
        if page is self.catalog_page and self.match_page.source is not None:
            self.catalog_page.use_sheet(self.match_page.source)
        if page is self.payments_page:
            # База оплат читается при открытии: просрочка пересчитывается по
            # текущей дате, а импорт мог пройти на другой вкладке.
            self.payments_page.restore()
            # Вход выполняется здесь же, и права становятся известны только
            # после него — поэтому кнопку раздела проверяем следом.
            self._sync_admin_access()
        if page is self.admin_page:
            self.admin_page.restore()
        if page is self.profile_page:
            # Показатели читаются заново: закрепление меняет администратор, и
            # цифра, показанная при запуске, к обеду может устареть.
            self.profile_page.restore()
        if page is self.claims_page:
            # Заявки заводят и закрывают другие люди: список, прочитанный при
            # запуске, к обеду устарел.
            self.claims_page.restore()
        if page is self.suppliers_page:
            # Список читается при каждом открытии: поставщик мог появиться,
            # пока пользователь сравнивал цены на соседней вкладке.
            self.suppliers_page.reload()
        if page is self.marking_page:
            # Сертификаты перечитываются при каждом открытии: носитель ключа
            # вставляют и вынимают, и список, прочитанный при запуске, может не
            # иметь отношения к тому, что подключено сейчас.
            self.marking_page.restore()
        if page is self.labels_page:
            self.labels_page.restore()
        if page is self.notes_page:
            self.notes_page.restore()
        if page is self.reports_page:
            # Профили и правила общие: коллега мог завести правило объединения,
            # пока вкладка была закрыта, и собирать отчёт по устаревшему набору
            # нельзя — расхождение всплывёт уже у поставщика.
            self.reports_page.restore()
        if page is self.history_page:
            # Список читается при каждом открытии: снимок мог появиться,
            # пока пользователь работал на другой странице.
            self.history_page.reload()
        if page is self.settings_page:
            sheet = self.match_page.target or self.match_page.source or self.catalog_page.sheet
            if sheet is not None:
                self.settings_page.show_mapping(sheet)

    # --- статус и уведомления -------------------------------------------------

    def _build_status_bar(self) -> None:
        bar = self.statusBar()
        bar.setStyleSheet(
            f"QStatusBar {{ background: {Palette.SURFACE}; border-top: 1px solid {Palette.BORDER};"
            f" color: {Palette.TEXT_MUTED}; }}")
        self._busy = QProgressBar(self)
        self._busy.setRange(0, 0)
        self._busy.setFixedWidth(120)
        self._busy.setVisible(False)
        bar.addPermanentWidget(self._busy)
        bar.showMessage("Готово")

    def _set_busy(self, busy: bool) -> None:
        self._busy.setVisible(busy)
        self.statusBar().showMessage("Обработка…" if busy else "Готово")

    def notify(self, text: str, kind: ToastKind = ToastKind.INFO) -> None:
        self.toasts.show(text, kind)

    def _check_updates_now(self) -> None:
        self.update_dialog.run_visible()

    # --- горячие клавиши ------------------------------------------------------

    def _build_actions(self) -> None:
        for index, page in enumerate(PAGES):
            self._add_action(page.shortcut, lambda i=index: self.show_page(i))
        self._add_action("F5", self._run_current)
        self._add_action(QKeySequence.StandardKey.Save, self._save_current)
        self._add_action(QKeySequence.StandardKey.Find, self._focus_search)
        self._add_action("Ctrl+O", self.match_page.source_picker.browse)
        self._add_action("Ctrl+Shift+O", self.match_page.target_picker.browse)
        self._add_action("Ctrl+R", self.match_page.open_last_session)
        self._add_action("Ctrl+P", lambda: self.show_page(PAGE_PROFILE))
        self._add_action("Ctrl+B", self.toggle_sidebar)
        self._add_action("Ctrl+Q", self.quit_application)

    def _add_action(self, shortcut, handler) -> None:
        action = QAction(self)
        action.setShortcut(QKeySequence(shortcut))
        action.setShortcutContext(Qt.ShortcutContext.ApplicationShortcut)
        action.triggered.connect(handler)
        self.addAction(action)

    def _run_current(self) -> None:
        """F5 запускает то, что делает открытая страница, а не только сопоставление."""
        page = _page_of(self.pages.currentWidget())
        if page is self.price_page:
            self.price_page.run_comparison()
        elif page is self.order_page:
            self.order_page.run_transfer()
        elif page is self.payments_page:
            self.payments_page.reload()
        elif page is self.reports_page:
            self.reports_page.run_build()
        elif page is self.marking_page:
            # Страница решает сама: подвкладок на ней три, и «запустить» на
            # каждой значит своё.
            self.marking_page.run_current()
        elif page is self.notes_page:
            # Запускать там нечего; F5 перечитывает список страниц.
            self.notes_page.restore()
        elif page is self.claims_page:
            self.claims_page.restore()
        elif self.show_page(PAGE_MATCH):
            self.match_page.run_matching()

    def _save_current(self) -> None:
        page = _page_of(self.pages.currentWidget())
        if page is self.price_page:
            self.price_page.export()
        elif page is self.order_page:
            self.order_page.save()
        elif page is self.reports_page:
            self.reports_page.save()
        elif page is self.marking_page:
            self.marking_page.save_current()
        elif page is self.notes_page:
            # Иначе Ctrl+S ушёл бы в сохранение результатов сопоставления.
            self.notes_page.save_now()
        else:
            self.match_page.save_results()

    def _focus_search(self) -> None:
        page = _page_of(self.pages.currentWidget())
        if page is self.catalog_page:
            self.catalog_page.focus_search()
        elif page is self.match_page:
            self.match_page.table_search.setFocus()
            self.match_page.table_search.selectAll()
        elif page is self.order_page:
            self.order_page.search.setFocus()
            self.order_page.search.selectAll()
        elif page is self.price_page:
            self.price_page.search.setFocus()
            self.price_page.search.selectAll()
        elif page is self.payments_page:
            self.payments_page.focus_search()
        elif page is self.suppliers_page:
            self.suppliers_page.focus_search()
        elif page is self.notes_page:
            self.notes_page.focus_search()
        elif page is self.claims_page:
            self.claims_page.focus_search()

    # --- состояние окна -------------------------------------------------------

    def _restore_geometry(self) -> None:
        if self.settings.window_geometry:
            self.restoreGeometry(QByteArray.fromBase64(self.settings.window_geometry.encode()))
            return
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(min(1420, screen.width() - 120), min(880, screen.height() - 100))
        self.move(screen.center() - self.rect().center())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.toasts.reposition()

    def closeEvent(self, event) -> None:
        self._save_state()
        if self._hides_to_tray():
            event.ignore()
            self.hide()
            return
        super().closeEvent(event)
        if self.tray is not None:
            self.tray.hide()
        # Без «выйти при закрытии последнего окна» цикл событий сам не остановится.
        QApplication.quit()

    def _save_state(self) -> None:
        # Правка, не дождавшаяся таймера автосохранения, иначе пропала бы.
        self.notes_page.flush()
        self.settings.window_geometry = self.saveGeometry().toBase64().data().decode()
        self.settings.splitter_sizes = self.match_page.splitter.sizes()
        self.settings.save()
