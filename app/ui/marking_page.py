"""Вкладка «Маркировка»: вход по сертификату и проверка кодов «Честного ЗНАКа».

Порядок на странице повторяет порядок работы: войти сертификатом, набрать коды
сканером, посмотреть, что о них знает система. Разбор кодов идёт на месте и без
сети — состав кода, повторы в пачке и испорченные коды видны ещё до входа, и
этим закрывается половина вопросов «что за коробка приехала».

Входов на странице два, и это не дублирование. Сертификатом входят в ГИС МТ и
True API — оттуда сведения о кодах. В СУЗ, которая коды выдаёт, сертификатом не
входят вовсе: она узнаёт устройство по трём постоянным реквизитам из личного
кабинета. Отсюда отдельная карточка рядом с картой входа, а не строка в
настройках.

Третья работа — сверка с документом — не требует ни того, ни другого входа.
Коды из УПД и коды с этикеток сравниваются на этом компьютере, и ни сеть, ни
сертификат для этого не нужны. Стоит она отдельной подвкладкой потому, что
отвечает на свой вопрос: проверка говорит, чей код и в обороте ли он, а сверка
— то ли приехало, что написано в документе.

Журнал сохраняет операции до отправки. После входа и при открытии страницы
ожидающие документы с известным номером опрашиваются без повторной отправки.
Вывод из оборота использует ГИС МТ, а продажа организации — отдельный обмен ЭДО.

Обращения к закрытому ключу уходят в фоновую задачу: подпись делает КриптоПро,
до окна ввода пароля проходят секунды, и всё это время окно не должно казаться
повисшим.
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Callable, Sequence
from uuid import UUID

from PySide6.QtCore import QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..core.marking import (
    CodeInfo,
    Contour,
    Credentials,
    GROUPS,
    Operation,
    OperationKind,
    OperationStatus,
    Organisation,
    PermitState,
    codes as codes_module,
)
from ..core.marking import check_export, code_import, deadlines, image_codes
from ..core.marking import application as application_module
from ..core.marking import catalog as marking_catalog
from ..core.marking import issue as issue_module
from ..core.marking import introduce as introduce_module
from ..core.marking import orders as orders_module, service
from ..core.marking import onec as onec_module
from ..core.marking import reconcile as reconcile_module, upd as upd_module
from ..core.marking import disband_approval, reaggregation, return_to_circulation
from ..core.marking.models import CodeState, same_group
from ..core.marking.onec import Catalog, LineMatch, MatchKind, OnecProblem
from ..core.marking.orders import ReleaseMethod
from ..core.marking.reconcile import Reconciliation, Scan, Verdict
from ..core.marking.upd import Document, Line, UpdProblem
from ..core.settings import AppSettings
from . import icons
from .tasks import run_task
from .theme import Metrics, Palette
from .widgets.common import (
    Badge,
    Card,
    Hint,
    MetricTile,
    SectionTitle,
    Subtitle,
    Title,
)
from .widgets.expiry_tab import ExpiryTab
from .widgets.issue_dialogs import IntroduceDialog, IssueDialog, PrintDialog
from .widgets.print_queue_dialog import PrintQueueDialog
from .widgets.bulk_issue_dialog import BulkIssueDialog
from .widgets.code_status_dialog import CodeStatusDialog
from ..core.marking import bulk_issue
from .widgets.order_dialog import OrderDialog, _plural
from .widgets.marking_dialogs import (
    CodeInfoDialog,
    NomenclatureDialog,
    OrderConfirmDialog,
    OrganisationDialog,
    permit_color,
    permits_text,
)
from .widgets.toast import ToastKind
from .widgets.sale_tab import SaleTab
from .widgets.sets_tab import SetsTab
from .widgets.marking_packages import PackagesDialog
from .widgets.marking_catalog import MarkingCatalogTab
from .widgets.withdrawal_tab import WithdrawalTab

# Высота таблицы результата, когда её развернули. В свёрнутом виде таблица
# занимает то, что осталось от окна, и на тысяче кодов это пять строк.
RESULT_EXPANDED_HEIGHT = 640
# Колонки таблицы «Что знает система», ширину которых задаёт содержимое.
_RESULT_FIT_COLUMNS = (1, 2, 3, 4)

_RESULT_INTRO = ("Проверка спрашивает «Честный ЗНАК» о каждом коде: чей он, в "
                 "обороте ли, не выведен ли уже и есть ли у него разрешительный "
                 "документ (РД) — без него 1С не примет товар.")

# Пауза перед пересчётом сводки по кодам. Сканер вводит код посимвольно, и
# разбор на каждое нажатие превратил бы одну пачку в тысячу разборов.
PARSE_DELAY = 250

# Сколько последних операций показывать в журнале.
JOURNAL_LIMIT = 50

# Подвкладки по порядку работы: сначала узнать, что за коды, потом сверить с
# документом, и отдельно — заказать свои.
CHECK_TAB = 0
RECONCILE_TAB = 1
ORDER_TAB = 2
# Срок годности по QR добавлен последним, чтобы не сдвигать номера прежних вкладок.
EXPIRY_TAB = 3
# Вывод из оборота добавлен следом по той же причине.
WITHDRAWAL_TAB = 4
# Продажа организации с выводом из оборота через УПД — последней, по той же причине.
SALE_TAB = 5
# Формирование наборов из ОСУ (косметика и бытовая химия и др.) — следом.
SETS_TAB = 6
CATALOG_TAB = 7

MARKING_TOOLS = (
    ("Проверка кодов", "scan"),
    ("Сверка с УПД", "reconcile"),
    ("Заказ кодов", "request"),
    ("Срок годности", "expiry"),
    ("Вывод из оборота", "withdrawal"),
    ("Продажа", "price"),
    ("Наборы", "sets"),
    ("Нацкаталог", "catalog"),
)

# Что делает открытая подвкладка и что ей нужно — одной строкой под заголовком.
TAB_SUBTITLES: dict[int, str] = {
    CHECK_TAB: "Статус и владелец кодов в «Честном ЗНАКе»",
    RECONCILE_TAB: "Сверка кодов с документом УПД",
    ORDER_TAB: "Заказ и получение кодов через СУЗ",
    EXPIRY_TAB: "Проверка срока годности по QR и кодам маркировки",
    WITHDRAWAL_TAB: "Документы о выводе из оборота. Отмена недоступна.",
    SALE_TAB: "Отправка УПД покупателю через «ЭДО Лайт»",
    SETS_TAB: "Формирование наборов из товаров, принятых по ОСУ",
    CATALOG_TAB: "Карточки товаров и статус отправки",
}

# Как выглядит ответ на скан при сверке. Кладовщик смотрит на товар, а на экран
# косится краем глаза, и различать ответы он должен цветом, а не чтением.
VERDICT_COLORS: dict[Verdict, tuple[str, str]] = {
    Verdict.MATCHED: (Palette.SUCCESS, Palette.SUCCESS_SOFT),
    Verdict.REPEAT: (Palette.WARNING, Palette.WARNING_SOFT),
    Verdict.UNKNOWN: (Palette.DANGER, Palette.DANGER_SOFT),
    Verdict.BROKEN: (Palette.DANGER, Palette.DANGER_SOFT),
}


class _CompactTabs(QTabWidget):
    """Вкладки, которые просят место по открытой странице, а не по самой высокой.

    Страница лежит в прокручиваемой области, а та растягивает её до
    предпочтительного размера. У обычного `QTabWidget` он считается по самой
    высокой вкладке из всех, и «Заказ кодов» вытягивался до высоты проверки
    кодов: страница становилась в полтора раза выше окна, а список заказов
    оказывался под нижним краем.

    Просить же минимум открытой страницы нельзя: у проверки кодов и сверки он
    занижен (плитки и подписи с переносом занимают больше), и карточки
    сжимались и налезали друг на друга. Поэтому просится предпочтительный
    размер открытой страницы — но только её. Скрытым страницам вертикаль
    объявлена игнорируемой, см. `_fit_to_current`.
    """

    def _chrome(self) -> int:
        """Высота всего, что вокруг страницы: полоса вкладок и рамка."""
        page = self.currentWidget()
        if page is None:
            return 0
        return max(0, super().minimumSizeHint().height()
                   - page.minimumSizeHint().height())

    def sizeHint(self) -> QSize:
        page = self.currentWidget()
        base = super().minimumSizeHint()
        if page is None:
            return base
        wanted = max(page.sizeHint().height(), page.minimumSizeHint().height())
        return QSize(max(base.width(), page.sizeHint().width()),
                     self._chrome() + wanted)

    def hasHeightForWidth(self) -> bool:
        page = self.currentWidget()
        return page is not None and page.hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        # «Высота от ширины» стопки страниц — максимум по всем, скрытым тоже.
        # Нужна только открытая: переносимые подписи на ней растут при сужении.
        page = self.currentWidget()
        if page is None or not page.hasHeightForWidth():
            return -1
        return self._chrome() + max(page.heightForWidth(width),
                                    page.minimumSizeHint().height())


class MarkingPage(QWidget):
    """Вход в систему маркировки, разбор кодов и проверка их в ГИС МТ."""

    def __init__(
        self,
        settings: AppSettings,
        notify: Callable[[str, ToastKind], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.notify = notify
        self._certificates: list = []
        # До первого чтения хранилища считаем, что КриптоПро есть: обратное
        # утверждение — вывод, а не догадка, и делать его до проверки нельзя.
        self._crypto_available = True
        self._batch = codes_module.Batch()
        self._result: list[CodeInfo] = []
        self._result_contour: Contour | None = None
        # Коды в том порядке, в каком они стоят в таблице результата: с
        # переключателем «только замечания» номер строки не равен номеру кода.
        self._shown: list[CodeInfo] = []
        self._journal: list[Operation] = []
        # Последний ответ СУЗ на проверку связи. Держится отдельно от реквизитов:
        # он относится к тому, что было в полях в момент проверки, и правка поля
        # его обесценивает.
        self._suz_answer = ""
        self._orders: list = []
        self._batches: list[issue_module.Batch] = []
        self._application_poll_attempts: dict[str, int] = {}
        # Документ, с которым идёт сверка, и её ход. Живут, пока открыто окно:
        # сверку начинают на приёмке и заканчивают через полчаса, уходя за
        # каждой следующей коробкой, и терять её при переключении вкладки
        # значило бы начинать сначала.
        self._upd: Document | None = None
        self._session: Reconciliation | None = None
        # Номенклатура 1С и то, как на неё легли строки документа. Держится
        # рядом со сверкой: выгрузка в 1С — её последний шаг, и разносить их
        # по разным местам значит заставить искать документ дважды.
        self._catalog: Catalog | None = None
        self._matches: list[LineMatch] = []
        self._busy = False
        self._polling_journal = False
        self._parse_timer = QTimer(self)
        self._parse_timer.setSingleShot(True)
        self._parse_timer.setInterval(PARSE_DELAY)
        self._parse_timer.timeout.connect(self._reparse)
        self._build()
        self._restore_choices()
        self._restore_catalog()
        self._sync_reconcile()
        self.reload_batches()
        self._sync_state()

    # --- разметка -------------------------------------------------------------

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(Metrics.PAD + 6, Metrics.PAD + 2, Metrics.PAD + 6,
                                Metrics.PAD)
        root.setSpacing(Metrics.GAP)

        heading = QHBoxLayout()
        heading.setSpacing(10)
        emblem = QLabel(self)
        emblem.setObjectName("MarkingEmblem")
        emblem.setPixmap(icons.marking_icon("marking").pixmap(QSize(26, 26), self.devicePixelRatioF()))
        emblem.setFixedSize(38, 38)
        emblem.setAlignment(Qt.AlignmentFlag.AlignCenter)
        heading.addWidget(emblem, 0, Qt.AlignmentFlag.AlignVCenter)

        title_block = QVBoxLayout()
        title_block.setSpacing(1)
        title_block.addWidget(Title("Маркировка", self))
        self.subtitle = Subtitle(TAB_SUBTITLES[CHECK_TAB], self)
        title_block.addWidget(self.subtitle)
        heading.addLayout(title_block, 1)

        self.identity_badge = Badge("", Palette.TEXT_MUTED, Palette.SURFACE_ALT, self)
        heading.addWidget(self.identity_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.contour_badge = Badge("", Palette.TEXT_MUTED, Palette.SURFACE_ALT, self)
        heading.addWidget(self.contour_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        # Памятка о сроках обязательной маркировки: можно ли продать вещь без
        # кода, знать нужно каждому сотруднику, а не только тому, кто ведёт
        # маркировку. Свёрнута, но о близкой дате напоминает прямо на кнопке.
        self.deadlines_button = QPushButton("Сроки маркировки", self)
        self.deadlines_button.setIcon(icons.marking_icon("expiry"))
        self.deadlines_button.setIconSize(QSize(18, 18))
        self.deadlines_button.setCheckable(True)
        self.deadlines_button.setToolTip(
            "Памятка: с какой даты по каждой товарной группе маркировка "
            "обязательна и что ещё впереди")
        self.deadlines_button.toggled.connect(self._toggle_deadlines)
        heading.addWidget(self.deadlines_button, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(heading)

        self.deadlines_card = Card(self)
        self.deadlines_text = QTextBrowser(self.deadlines_card)
        self.deadlines_text.setFrameShape(QFrame.Shape.NoFrame)
        self.deadlines_text.setOpenExternalLinks(True)
        self.deadlines_text.setMinimumHeight(260)
        self.deadlines_text.setMaximumHeight(340)
        self.deadlines_card.body().addWidget(self.deadlines_text)
        self.deadlines_card.hide()
        root.addWidget(self.deadlines_card)

        # Стопка сохраняет отдельное состояние каждого инструмента.
        self.tabs = _CompactTabs(self)
        self.tabs.setObjectName("MarkingContent")
        self.tabs.addTab(self._check_tab(), "Проверка кодов")
        self.tabs.addTab(self._reconcile_tab(), "Сверка кодов маркировки")
        self.tabs.addTab(self._order_tab(), "Заказ кодов")
        # Срок годности читается из самого QR и от входа не зависит, как и сверка.
        self.expiry_tab = ExpiryTab(self.settings, self.notify, self)
        self.tabs.addTab(self.expiry_tab, "Срок годности")
        # Вывод из оборота — документ, который уходит в «Честный ЗНАК» от имени
        # организации, поэтому ему нужны контур, сертификат и ИНН этой страницы.
        self.withdrawal_tab = WithdrawalTab(
            self.settings, self.notify, self,
            contour=lambda: self.contour, thumbprint=lambda: self.thumbprint,
            inn=self._participant_inn, organisations=self._saved_organisations)
        self.withdrawal_tab.journal_changed.connect(self.reload_journal)
        self.tabs.addTab(self.withdrawal_tab, "Вывод из оборота")
        # Продажа организации для её нужд: УПД с признаком вывода из оборота. Ей,
        # как и выводу, нужны контур, сертификат и ИНН этой страницы.
        self.sale_tab = SaleTab(
            self.settings, self.notify, self,
            contour=lambda: self.contour, thumbprint=lambda: self.thumbprint,
            inn=self._participant_inn)
        self.sale_tab.journal_changed.connect(self.reload_journal)
        self.tabs.addTab(self.sale_tab, "Продажа")
        # Формирование наборов из товаров, принятых по ОСУ (`AGGREGATION_DOCUMENT`).
        self.sets_tab = SetsTab(
            self.settings, self.notify, self,
            contour=lambda: self.contour, thumbprint=lambda: self.thumbprint,
            inn=self._participant_inn, organisations=self._saved_organisations)
        self.sets_tab.journal_changed.connect(self.reload_journal)
        self.tabs.addTab(self.sets_tab, "Формирование наборов")
        self.marking_catalog_tab = MarkingCatalogTab(lambda: self.contour, self)
        self.tabs.addTab(self.marking_catalog_tab, "Национальный каталог")
        self.tabs.tabBar().hide()
        root.addLayout(self._tools_layout())
        # Сверку ведут сканером, а сканер печатает туда, где курсор. Ставить его
        # в поле сканирования при открытии вкладки — не удобство, а условие
        # работы: иначе первый же код уедет в поле поиска или в никуда.
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)
        for tabs in (self.tabs, self.order_tabs):
            tabs.currentChanged.connect(lambda _index, tabs=tabs: _fit_to_current(tabs))
            _fit_to_current(tabs)

    def _tools_layout(self) -> QGridLayout:
        layout = QGridLayout()
        layout.setSpacing(8)
        self.tools = QButtonGroup(self)
        for index, (title, icon_name) in enumerate(MARKING_TOOLS):
            button = QPushButton(title, self)
            button.setObjectName("MarkingTool")
            button.setCheckable(True)
            button.setChecked(index == self.tabs.currentIndex())
            button.setIcon(icons.marking_icon(icon_name))
            button.setIconSize(QSize(24, 24))
            button.setToolTip(self.tabs.tabText(index))
            button.setAccessibleName(self.tabs.tabText(index))
            self.tools.addButton(button, index)
            layout.addWidget(button, index // 4, index % 4)
        for column in range(4):
            layout.setColumnStretch(column, 1)
        self.tools.idClicked.connect(self.tabs.setCurrentIndex)
        return layout

    def _check_tab(self) -> QWidget:
        page = QWidget(self)
        body = QVBoxLayout(page)
        body.setContentsMargins(0, Metrics.GAP, 0, 0)
        body.setSpacing(Metrics.GAP)
        body.addWidget(self._session_card())
        body.addWidget(self._codes_card())
        body.addWidget(self._result_card(), 1)
        body.addWidget(self._journal_card())
        return page

    def _reconcile_tab(self) -> QWidget:
        """Сверка приехавшего товара с кодами из УПД.

        Стоит рядом с проверкой кодов, а не вместо неё: проверка спрашивает
        «Честный ЗНАК», чей код и в обороте ли он, а сверка отвечает на другой
        вопрос — то ли приехало, что написано в документе. Для сверки не нужны
        ни сертификат, ни сеть: обе стороны сравнения лежат на этом компьютере.
        """
        page = QWidget(self)
        body = QVBoxLayout(page)
        body.setContentsMargins(0, Metrics.GAP, 0, 0)
        body.setSpacing(Metrics.GAP)
        body.addWidget(self._upd_card())
        body.addWidget(self._scan_card())
        body.addWidget(self._progress_card(), 1)
        body.addWidget(self._onec_card())
        body.addWidget(self._extra_card())
        return page

    def _order_tab(self) -> QWidget:
        page = QWidget(self)
        body = QVBoxLayout(page)
        body.setContentsMargins(0, Metrics.GAP, 0, 0)
        body.setSpacing(Metrics.GAP)
        # Две подвкладки по порядку работы: сначала заказать и забрать коды,
        # потом напечатать и ввести в оборот. Всё на одном экране вытеснило бы
        # список заказов за нижний край окна.
        self.order_tabs = _CompactTabs(page)
        self.order_tabs.setDocumentMode(True)
        self.order_tabs.setIconSize(QSize(20, 20))
        order = QWidget(self.order_tabs)
        order_body = QVBoxLayout(order)
        order_body.setContentsMargins(0, Metrics.GAP, 0, 0)
        order_body.setSpacing(Metrics.GAP)
        order_body.addWidget(self._suz_card())
        order_body.addWidget(self._orders_card(), 1)
        self.order_tabs.addTab(order, icons.marking_icon("request"), "Заказ и получение кодов")
        issued = QWidget(self.order_tabs)
        issued_body = QVBoxLayout(issued)
        issued_body.setContentsMargins(0, Metrics.GAP, 0, 0)
        issued_body.setSpacing(Metrics.GAP)
        issued_body.addWidget(self._batches_card(), 1)
        self.order_tabs.addTab(issued, icons.marking_icon("print"), "Печать и ввод в оборот")
        body.addWidget(self.order_tabs, 1)
        return page

    def _session_card(self) -> Card:
        card = Card(self)
        body = card.body()

        header = self._section_header(card, "Вход в «Честный ЗНАК»", "certificate")
        self.certificates_button = self._action(card, "Обновить список", "refresh",
                                                self.reload_certificates)
        self.certificates_button.setToolTip("Обновить список сертификатов")
        self.organisation_button = self._action(card, "Организация", "certificate",
                                                self.choose_organisation)
        self.organisation_button.setToolTip(
            "Под какой организацией входить, если сертификат действует "
            "за нескольких")
        self.login_button = self._action(card, "Войти", "key", self.sign_in)
        self.login_button.setObjectName("Primary")
        self.logout_button = self._action(card, "Выйти", "unlink", self.sign_out)
        for button in (self.organisation_button, self.login_button, self.logout_button):
            header.addWidget(button)
        body.addLayout(header)

        chooser = QHBoxLayout()
        chooser.setSpacing(9)
        self.contour_box = QComboBox(card)
        for contour in (Contour.SANDBOX, Contour.PRODUCTION):
            self.contour_box.addItem(contour.title, contour.value)
        self.contour_box.currentIndexChanged.connect(self._on_contour_changed)
        chooser.addWidget(self.contour_box)
        self.certificate_box = QComboBox(card)
        self.certificate_box.setMinimumWidth(320)
        self.certificate_box.currentIndexChanged.connect(self._on_certificate_changed)
        chooser.addWidget(self.certificate_box, 1)
        chooser.addWidget(self.certificates_button)
        body.addLayout(chooser)

        self.session_hint = Hint("", card)
        body.addWidget(self.session_hint)
        return card

    def _suz_card(self) -> Card:
        """Реквизиты станции управления заказами.

        Отдельной карточкой, а не строкой в настройках: это второй вход,
        независимый от сертификата. Сертификатом входят в ГИС МТ, реквизитами —
        в СУЗ, и путать их нельзя. Реквизиты свои у каждого контура, поэтому
        поля перечитываются при переключении.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Станция управления заказами (СУЗ)", "request")
        header.addStretch(1)
        actions = QHBoxLayout()
        actions.setSpacing(9)
        # Профиль — набор реквизитов одной организации. Выбор переключает все
        # поля разом, и вписывать ОМС ID с токеном при смене организации не надо.
        self.suz_profile_box = QComboBox(card)
        self.suz_profile_box.setEditable(True)
        self.suz_profile_box.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.suz_profile_box.setCompleter(None)
        self.suz_profile_box.setMinimumWidth(230)
        self.suz_profile_box.lineEdit().setPlaceholderText(
            "Профиль — название организации")
        self.suz_profile_box.setToolTip(
            "Реквизиты СУЗ каждой организации запоминаются под своим названием. "
            "Выберите профиль в списке — и ОМС ID, соединение, токен и ИНН "
            "переключатся разом. Новый профиль: впишите название и нажмите "
            "«Сохранить».")
        self.suz_profile_box.activated.connect(self._use_suz_profile)
        actions.addWidget(self.suz_profile_box, 1)
        self.suz_token_button = self._action(card, "Получить токен", "key",
                                             self.sign_in_suz)
        self.suz_token_button.setToolTip(
            "Взять токен у СУЗ по сертификату — вместо переноса чужого из "
            "другой программы")
        self.suz_check_button = self._action(card, "Проверить соединение", "run",
                                             self.check_suz)
        self.suz_check_button.setObjectName("Primary")
        # Сохранить и забыть относятся к самим полям, поэтому лежат под ними и
        # прячутся вместе с ними: в шапке им нет места, а нужны они только
        # тому, кто правит реквизиты.
        self.suz_save_button = self._action(card, "Сохранить", "save", self.save_suz)
        self.suz_forget_button = self._action(card, "Забыть", "clear", self.forget_suz)
        self.suz_toggle = self._action(card, "Реквизиты", "settings",
                                       self._toggle_suz)
        self.suz_toggle.setToolTip(
            "Показать или скрыть поля реквизитов. Когда соединение настроено, "
            "они свёрнуты — освобождают место списку заказов")
        for button in (self.suz_toggle, self.suz_token_button,
                       self.suz_check_button):
            actions.addWidget(button)
        body.addLayout(header)
        body.addLayout(actions)

        # Поля — в своём виджете, чтобы сворачивать их разом. Подсказка под
        # ними остаётся на виду всегда: в ней итог проверки соединения.
        self.suz_form = QWidget(card)
        form = QFormLayout(self.suz_form)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(9)
        self.oms_edit = QLineEdit(card)
        self.oms_edit.setPlaceholderText("Идентификатор ОМС из личного кабинета СУЗ")
        form.addRow("ОМС ID", self.oms_edit)

        self.connection_edit = QLineEdit(card)
        self.connection_edit.setPlaceholderText(
            "Из личного кабинета СУЗ — нужен для кнопки «Получить токен»")
        form.addRow("Идентификатор соединения", self.connection_edit)

        token_row = QHBoxLayout()
        token_row.setSpacing(9)
        self.token_edit = QLineEdit(card)
        # Токен равносилен доступу к заказу кодов от имени организации, а
        # вписывают его при коллегах и на общем экране. Показать можно, но по
        # своему решению, а не по умолчанию.
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Токен устройства")
        token_row.addWidget(self.token_edit, 1)
        self.token_shown = QCheckBox("Показать", card)
        self.token_shown.toggled.connect(self._on_token_shown)
        token_row.addWidget(self.token_shown)
        form.addRow("Токен", token_row)

        self.suz_host_edit = QLineEdit(card)
        self.suz_host_edit.setPlaceholderText(
            "Пусто — облачная СУЗ. Адрес нужен только локальной станции")
        form.addRow("Адрес СУЗ", self.suz_host_edit)
        buttons = QHBoxLayout()
        buttons.setSpacing(9)
        buttons.addStretch(1)
        buttons.addWidget(self.suz_save_button)
        buttons.addWidget(self.suz_forget_button)
        form.addRow("", buttons)
        body.addWidget(self.suz_form)

        for field in (self.oms_edit, self.connection_edit, self.token_edit,
                      self.suz_host_edit):
            field.textChanged.connect(self._sync_suz_hint)

        self.suz_hint = Hint("", card)
        body.addWidget(self.suz_hint)
        return card

    def _orders_card(self) -> Card:
        """Заказы кодов и остаток в буферах.

        Смотрят сюда ради одного числа: сколько кодов ещё можно забрать. Оно и
        отвечает на вопрос «хватит ли», а «сколько заказывали» не отвечает —
        часть кодов давно забрана.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Заказы кодов", "order")
        header.addStretch(1)
        secondary = QHBoxLayout()
        secondary.setSpacing(9)
        # Заказ — главное действие вкладки, и стоит оно там же, где список его
        # результатов: отдельная карточка ради одной кнопки отнимала высоту у
        # самого списка и выталкивала его за нижний край окна.
        self.order_button = self._action(card, "Заказать коды…", "request",
                                         self.new_order)
        self.order_button.setObjectName("Primary")
        self.order_button.setToolTip(
            "Откроется отдельное окно: в нём можно заказать сразу много товаров "
            "с разными GTIN — список вставляется целиком из Excel")
        header.addWidget(self.order_button)
        self.fetch_button = self._action(card, "Получить коды…", "download",
                                         self.fetch_codes)
        self.fetch_button.setToolTip(
            "Забирает коды из буфера выбранного заказа и сохраняет их на диск. "
            "Коды выдаются безвозвратно")
        header.addWidget(self.fetch_button)
        self.recover_button = self._action(card, "Восстановить", "history",
                                           self.recover_codes)
        self.recover_button.setToolTip(
            "Возвращает блоки, которые СУЗ уже выдала, а на этом компьютере их нет")
        secondary.addWidget(self.recover_button)
        self.close_order_button = self._action(card, "Закрыть заказ…", "close",
                                               self.close_order)
        self.close_order_button.setToolTip(
            "Закрывает выбранные заказы в СУЗ, когда коды по ним уже получены "
            "или СУЗ сообщила об ошибке. "
            "Несколько заказов выбираются с Ctrl или Shift. Необратимо: после "
            "закрытия потерянный блок кодов не вернуть")
        self.close_order_button.setEnabled(False)
        secondary.addWidget(self.close_order_button)
        self.archive_order_button = self._action(
            card, "Убрать отклонённый", "filter", self.archive_order)
        self.archive_order_button.setToolTip(
            "Отклонённый заказ уже завершён в СУЗ. Убирает его только из "
            "списка на этом компьютере")
        self.archive_order_button.setEnabled(False)
        secondary.addWidget(self.archive_order_button)
        self.show_archived_orders = QCheckBox("Показать скрытые", card)
        self.show_archived_orders.toggled.connect(self.reload_orders)
        secondary.addWidget(self.show_archived_orders)
        secondary.addStretch(1)
        self.orders_button = self._icon_action(card, "Обновить список заказов",
                                               "refresh", self.reload_orders)
        header.addWidget(self.orders_button)
        body.addLayout(header)
        body.addLayout(secondary)

        # Итог последнего заказа. Пока заказов не отправляли, строка пуста.
        self.order_hint = Hint("", card)
        body.addWidget(self.order_hint)

        self.orders = QTableWidget(0, 6, card)
        self.orders.setHorizontalHeaderLabels(
            ["Заказ", "Создан", "Состояние", "Товаров", "Получено",
             "Кодов доступно"])
        self.orders.verticalHeader().setVisible(False)
        self.orders.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.orders.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.orders.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.orders.setMinimumHeight(150)
        self.orders.itemSelectionChanged.connect(self._sync_order_buttons)
        head = self.orders.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3, 4, 5):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        body.addWidget(self.orders, 1)

        self.orders_hint = Hint("", card)
        body.addWidget(self.orders_hint)
        return card

    def _batches_card(self) -> Card:
        """Полученные блоки кодов: что напечатано и что введено в оборот.

        Блок здесь — не запись о заказе, а файл на диске с самими кодами. Он
        единственная копия оплаченного, поэтому список читается с диска, а не
        из памяти страницы: после перезапуска всё на месте, и допечатать
        прерванное можно с той же этикетки.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Полученные коды", "print")
        header.addStretch(1)
        secondary = QHBoxLayout()
        secondary.setSpacing(9)
        self.batch_print_button = self._action(card, "Печать…", "print",
                                               self.print_batch)
        self.batch_print_button.setObjectName("Primary")
        header.addWidget(self.batch_print_button)
        self.batch_introduce_button = self._action(
            card, "Ввод в оборот…", "export", self.introduce_batch)
        header.addWidget(self.batch_introduce_button)
        self.batch_application_button = self._action(
            card, "Нанесение…", "check", self.send_set_application)
        self.batch_application_button.setToolTip(
            "Подписать и отправить отчёт о нанесении КИН набора в СУЗ")
        self.batch_application_status_button = self._action(
            card, "Статус нанесения", "refresh",
            lambda: self.check_set_application_status())
        self.batch_sets_button = self._action(
            card, "В наборы…", "sets", self.send_batches_to_sets)
        self.batch_sets_button.setToolTip(
            "Передать КИН из выбранных сохранённых блоков во вкладку «Формирование наборов»")
        self.batch_status_button = self._action(
            card, "Статус документа", "refresh", self.refresh_document_status)
        self.batch_status_button.setToolTip(
            "Спрашивает «Честный ЗНАК», чем закончилась проверка отправленного документа")
        secondary.addWidget(self.batch_status_button)
        self.batch_delete_button = self._action(card, "Удалить", "trash",
                                                self.delete_batch)
        self.batch_delete_button.setToolTip(
            "Убирает выбранный блок из списка. Файл с кодами не стирается, а "
            "переезжает в подпапку «deleted» — вернуть его можно руками")
        self.batch_delete_button.setEnabled(False)
        secondary.addWidget(self.batch_delete_button)
        secondary.addWidget(self._action(card, "Статусы марок", "scan", self.show_batch_statuses))
        secondary.addStretch(1)
        header.addWidget(self._icon_action(card, "Открыть папку с кодами", "folder",
                                           self.open_batches_folder))
        header.addWidget(self._icon_action(card, "Обновить список блоков", "refresh",
                                           self.reload_batches))
        body.addLayout(header)
        body.addLayout(secondary)

        sets_actions = QHBoxLayout()
        sets_actions.setSpacing(9)
        sets_actions.addWidget(QLabel("КИН наборов:", card))
        sets_actions.addWidget(self.batch_application_button)
        sets_actions.addWidget(self.batch_application_status_button)
        sets_actions.addWidget(self.batch_sets_button)
        sets_actions.addStretch(1)
        body.addLayout(sets_actions)

        self.batches = QTableWidget(0, 6, card)
        self.batches.setHorizontalHeaderLabels(
            ["Получен", "Товар", "Всего", "Напечатано", "Ввод в оборот", "Нанесение"])
        self.batches.verticalHeader().setVisible(False)
        self.batches.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.batches.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.batches.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        head = self.batches.horizontalHeader()
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (0, 2, 3, 4, 5):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.batches.itemDoubleClicked.connect(lambda _item: self.print_batch())
        self.batches.itemSelectionChanged.connect(self._sync_batches_hint)
        body.addWidget(self.batches, 1)

        self.batches_hint = Hint("", card)
        self.batches_hint.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.batches_hint)
        return card

    def _codes_card(self) -> Card:
        card = Card(self)
        body = card.body()

        header = self._section_header(card, "Коды", "scan")
        self.load_codes_button = self._action(card, "Взять из файла", "open", self.load_file)
        self.load_codes_button.setToolTip("Загрузить коды из PDF, CSV, TXT или с фото")
        header.addWidget(self.load_codes_button)
        self.save_codes_button = self._action(card, "Сохранить CSV", "export", self.save_codes)
        self.save_codes_button.setEnabled(False)
        header.addWidget(self.save_codes_button)
        self.clear_codes_button = self._action(card, "Очистить", "clear", self.clear_codes)
        header.addWidget(self.clear_codes_button)
        body.addLayout(header)

        self.codes_edit = QPlainTextEdit(card)
        self.codes_edit.setObjectName("MarkingText")
        self.codes_edit.setPlaceholderText(
            "Сканируйте коды сюда или вставьте списком — по одному в строке")
        self.codes_edit.setMinimumHeight(120)
        self.codes_edit.textChanged.connect(self._parse_timer.start)
        body.addWidget(self.codes_edit)

        tiles = QHBoxLayout()
        tiles.setSpacing(Metrics.GAP)
        self.tile_codes = MetricTile("Кодов", Palette.PRIMARY, card)
        self.tile_items = MetricTile("Товаров", Palette.INFO, card)
        self.tile_broken = MetricTile("Не разобрано", Palette.DANGER, card)
        self.tile_repeats = MetricTile("Повторов", Palette.WARNING, card)
        for tile in (self.tile_codes, self.tile_items, self.tile_broken,
                     self.tile_repeats):
            tile.setObjectName("MarkingMetric")
            tiles.addWidget(tile, 1)
        body.addLayout(tiles)

        self.codes_hint = Hint("Пока ни одного кода.", card)
        body.addWidget(self.codes_hint)
        self.codes_import_report = QPlainTextEdit(card)
        self.codes_import_report.setReadOnly(True)
        self.codes_import_report.setAccessibleName("Итог импорта кодов")
        self.codes_import_report.setMaximumHeight(144)
        self.codes_import_report.hide()
        body.addWidget(self.codes_import_report)

        actions = QHBoxLayout()
        actions.setSpacing(9)
        self.check_button = self._action(card, "Проверить (F5)", "scan", self.run_check)
        self.check_button.setObjectName("Primary")
        actions.addWidget(self.check_button)
        self.fresh_box = QCheckBox("Спросить заново, не подставляя прошлые ответы",
                                   card)
        self.fresh_box.setToolTip(
            "Состояние кода меняется, и вчерашний ответ «в обороте» ничего не "
            "говорит о сегодняшнем")
        actions.addWidget(self.fresh_box)
        actions.addStretch(1)
        body.addLayout(actions)
        return card

    def _result_card(self) -> Card:
        card = Card(self)
        body = card.body()

        header = self._section_header(card, "Что знает система", "report")
        filters = QHBoxLayout()
        filters.setSpacing(9)
        self.problems_box = QCheckBox("Только замечания", card)
        self.problems_box.stateChanged.connect(self._fill_result)
        filters.addWidget(self.problems_box)
        # Отдельный отбор, а не «Только замечания»: до приёмки владелец у всех
        # кодов УПД — поставщик, и «чужими» с замечаниями оказываются все.
        self.permits_box = QCheckBox("Только без РД", card)
        self.permits_box.setToolTip(
            "Коды без действующего разрешительного документа — их 1С не примет. "
            "Этот список выгружают и отправляют поставщику")
        self.permits_box.stateChanged.connect(self._fill_result)
        filters.addWidget(self.permits_box)
        filters.addStretch(1)
        self.result_export = self._action(card, "Выгрузить в Excel", "export",
                                          self.export_result)
        self.result_export.setToolTip(
            "Сохранить коды, которые сейчас видны в таблице, с учётом отбора — "
            "например, список кодов без РД для поставщика")
        self.result_export.setEnabled(False)
        header.addWidget(self.result_export)
        self.result_expand = self._action(card, "Развернуть", "expand",
                                          self._toggle_result)
        self.result_expand.setToolTip(
            "Растянуть таблицу по высоте, чтобы видеть больше строк. "
            "Двойной щелчок по строке открывает сведения о коде и действия с ним")
        header.addWidget(self.result_expand)
        body.addLayout(header)
        body.addLayout(filters)

        tiles = QHBoxLayout()
        tiles.setSpacing(Metrics.GAP)
        self.tile_circulation = MetricTile("В обороте", Palette.SUCCESS, card)
        self.tile_elsewhere = MetricTile("Не в обороте", Palette.WARNING, card)
        self.tile_alien = MetricTile("Чужих", Palette.INFO, card)
        self.tile_missing = MetricTile("Не найдено", Palette.DANGER, card)
        self.tile_permits = MetricTile("Без РД", Palette.DANGER, card)
        self.tile_permits.setToolTip(
            "Коды без действующей разрешительной документации (декларации или "
            "сертификата). 1С на приёмке отвечает по ним «Некорректный статус "
            "РД». Исправляет тот, кто вводил код в оборот, — поставщик")
        for tile in (self.tile_circulation, self.tile_elsewhere, self.tile_alien,
                     self.tile_missing, self.tile_permits):
            tile.setObjectName("MarkingMetric")
            tiles.addWidget(tile, 1)
        body.addLayout(tiles)

        self.result = QTableWidget(0, 6, card)
        self.result.setHorizontalHeaderLabels(
            ["Товар", "Код", "Состояние", "Владелец", "РД", "Замечания"])
        self.result.verticalHeader().setVisible(False)
        self.result.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.result.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.result.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.result.setAlternatingRowColors(True)
        self.result.cellDoubleClicked.connect(self._on_result_activated)
        head = self.result.horizontalHeader()
        # Код, состояние и владелец показываются целиком: обрезанное «Выве…»
        # вместо «Выведен из оборота» превращает главную колонку в загадку.
        # Замечание бывает длинным, поэтому ему отведена своя ширина — иначе
        # одна многословная строка сжимает название товара до многоточия.
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in _RESULT_FIT_COLUMNS:
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.result.setColumnWidth(5, 240)
        body.addWidget(self.result, 1)

        footer = QHBoxLayout()
        self.result_hint = Hint(_RESULT_INTRO, card)
        footer.addWidget(self.result_hint, 1)
        self.result_return = self._action(
            card, "Вернуть в оборот…", "refresh", self._return_checked_codes)
        self.result_return.hide()
        footer.addWidget(self.result_return)
        self.result_disband = self._action(
            card, "Расформировать наборы…", "unlink", self._disband_checked_sets)
        self.result_disband.setToolTip(
            "Выделите нужные наборы в таблице через Ctrl+щелчок или Shift+щелчок")
        self.result_disband.hide()
        footer.addWidget(self.result_disband)
        self.result_print = self._action(card, "Печать этикеток…", "print",
                                         self.print_selected_codes)
        self.result_print.setToolTip(
            "Выберите строки через Ctrl+щелчок или Shift+щелчок, "
            "затем откройте печать этикеток")
        self.result_print.setEnabled(False)
        self.result.itemSelectionChanged.connect(self._sync_result_print)
        self.result.itemSelectionChanged.connect(self._sync_result_disband)
        footer.addWidget(self.result_print, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(footer)
        return card

    def _journal_card(self) -> Card:
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Журнал операций", "history")
        header.addStretch(1)
        header.addWidget(self._action(card, "Обновить журнал", "refresh", self.reload_journal))
        self.journal_status_button = self._action(
            card, "Обновить статусы", "refresh", self.refresh_journal_statuses)
        self.journal_status_button.setToolTip(
            "Узнать результат отправленных документов в текущем контуре")
        header.addWidget(self.journal_status_button)
        body.addLayout(header)

        self.journal = QTableWidget(0, 5, card)
        self.journal.setHorizontalHeaderLabels(
            ["Когда", "Операция", "Кодов", "Контур", "Состояние"])
        self.journal.verticalHeader().setVisible(False)
        self.journal.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.journal.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.journal.setMaximumHeight(170)
        head = self.journal.horizontalHeader()
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column in (0, 2, 3, 4):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        body.addWidget(self.journal)

        self.journal_hint = Hint("", card)
        body.addWidget(self.journal_hint)
        return card

    # --- карточки сверки ------------------------------------------------------

    def _upd_card(self) -> Card:
        """Документ, с которым сверяемся.

        Берётся тот самый XML, что приходит по ЭДО, — он лежит в папке рядом с
        печатной формой, и в нём перечислен каждый экземпляр. Архив, скачанный
        из Диадока целиком, тоже подходит: распаковывать его ради одного файла
        человеку незачем.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Документ", "reconcile")
        header.addStretch(1)
        self.upd_button = self._action(card, "Загрузить УПД", "open", self.load_upd)
        self.upd_button.setObjectName("Primary")
        self.upd_check_button = self._action(card, "Спросить «Честный ЗНАК»",
                                             "marking", self.codes_to_check)
        self.upd_check_button.setToolTip(
            "Перенести коды документа на вкладку «Проверка кодов»: сверка "
            "говорит, то ли приехало, а «Честный ЗНАК» — чьё оно и в обороте ли")
        self.upd_report_button = self._action(card, "Акт сверки", "export",
                                              self.save_report)
        self.upd_forget_button = self._action(card, "Убрать", "clear", self.forget_upd)
        for button in (self.upd_button, self.upd_check_button,
                       self.upd_report_button, self.upd_forget_button):
            header.addWidget(button)
        body.addLayout(header)

        self.upd_hint = Hint("", card)
        body.addWidget(self.upd_hint)
        return card

    def _scan_card(self) -> Card:
        """Поле сканирования и ответ на последний скан.

        Ответ вынесен в отдельную широкую плашку с цветом во всю ширину. Читать
        его некогда: вещь в руках, следующая в коробке, и различаться ответы
        должны раньше, чем прочитаны, — зелёное значит «клади», красное значит
        «остановись».
        """
        card = Card(self)
        body = card.body()

        header = self._section_header(card, "Сканирование", "scan")
        self.undo_button = self._action(card, "Отменить скан", "reset",
                                        self.undo_scan)
        self.undo_button.setToolTip(
            "Снять последний скан — если пикнули не ту вещь")
        header.addWidget(self.undo_button)
        self.restart_button = self._action(card, "Начать заново", "refresh",
                                           self.restart_reconcile)
        header.addWidget(self.restart_button)
        body.addLayout(header)

        self.scan_edit = QLineEdit(card)
        self.scan_edit.setObjectName("MarkingScan")
        self.scan_edit.setPlaceholderText(
            "Наведите сканер на DataMatrix — код придёт сюда сам")
        self.scan_edit.setMinimumHeight(38)
        self.scan_edit.returnPressed.connect(self.accept_scan)
        body.addWidget(self.scan_edit)

        # Плашка ответа появляется с первым сканом: пустая, она держала под
        # полем полосу в полсотни пикселей, а место нужно таблице позиций.
        self.verdict_label = QLabel("", card)
        self.verdict_label.setWordWrap(True)
        self.verdict_label.setMinimumHeight(46)
        self.verdict_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.verdict_label.hide()
        body.addWidget(self.verdict_label)

        # Цифры документа и хода сверки стоят одним рядом и появляются вместе
        # с документом: шесть нулей в два ряда до загрузки УПД только отодвигали
        # таблицу позиций за край окна.
        self.scan_tiles = QWidget(card)
        tiles = QHBoxLayout(self.scan_tiles)
        tiles.setContentsMargins(0, 0, 0, 0)
        tiles.setSpacing(Metrics.GAP)
        self.tile_upd_lines = MetricTile("Позиций", Palette.INFO, card)
        self.tile_upd_codes = MetricTile("Кодов в документе", Palette.PRIMARY, card)
        self.tile_scanned = MetricTile("Сверено", Palette.SUCCESS, card)
        self.tile_left = MetricTile("Осталось", Palette.PRIMARY, card)
        self.tile_extra = MetricTile("Лишних", Palette.DANGER, card)
        self.tile_scan_repeats = MetricTile("Повторов", Palette.WARNING, card)
        for tile in (self.tile_upd_lines, self.tile_upd_codes, self.tile_scanned,
                     self.tile_left, self.tile_extra, self.tile_scan_repeats):
            tile.setObjectName("MarkingMetric")
            tiles.addWidget(tile, 1)
        body.addWidget(self.scan_tiles)

        self.sound_box = QCheckBox("Звук при расхождении", card)
        self.sound_box.setToolTip(
            "Смотреть на экран после каждой вещи некогда — о расхождении лучше "
            "услышать")
        self.sound_box.setChecked(self.settings.marking_reconcile_sound)
        self.sound_box.toggled.connect(self._on_sound_changed)
        body.addWidget(self.sound_box)

        self.scan_hint = Hint("", card)
        body.addWidget(self.scan_hint)
        return card

    def _progress_card(self) -> Card:
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Позиции документа", "report")
        header.addStretch(1)
        self.open_only_box = QCheckBox("Только незакрытые", card)
        self.open_only_box.setToolTip(
            "Оставить строки, по которым сверено не всё")
        self.open_only_box.stateChanged.connect(self._fill_progress)
        header.addWidget(self.open_only_box)
        self.upd_expiry_button = self._action(card, "В срок годности", "calendar",
                                              self.codes_to_expiry)
        self.upd_expiry_button.setToolTip(
            "Перенести отсканированные при сверке коды на вкладку «Срок "
            "годности»: срок спросится у «Честного ЗНАКа» разом на все коды")
        header.addWidget(self.upd_expiry_button)
        self.progress_expand = self._action(card, "Развернуть", "expand",
                                            self._toggle_progress)
        self.progress_expand.setToolTip(
            "Растянуть таблицу по высоте, чтобы видеть больше позиций документа")
        header.addWidget(self.progress_expand)
        body.addLayout(header)

        self.progress = QTableWidget(0, 6, card)
        self.progress.setHorizontalHeaderLabels(
            ["Товар", "Код товара", "По документу", "Сверено", "Состояние",
             "Номенклатура 1С"])
        self.progress.verticalHeader().setVisible(False)
        self.progress.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.progress.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.progress.setAlternatingRowColors(True)
        # Двойной щелчок по строке — привязать номенклатуру. Правится оно ровно
        # там, где видно, что не сошлось, а не в отдельном окне со списком.
        self.progress.itemDoubleClicked.connect(self._on_progress_activated)
        head = self.progress.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2, 3, 4):
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(5, QHeaderView.ResizeMode.Interactive)
        self.progress.setColumnWidth(5, 210)
        body.addWidget(self.progress, 1)

        self.progress_hint = Hint(
            "Сверка идёт без сети и без сертификата: документ и коды на товаре "
            "сравниваются на этом компьютере.", card)
        body.addWidget(self.progress_hint)
        return card

    def _onec_card(self) -> Card:
        """Последний шаг приёмки: завести сверенные коды в 1С.

        Номенклатура берётся из выгрузки 1С — связать название поставщика с
        кодом номенклатуры больше неоткуда. Путь к выгрузке запоминается и
        перечитывается сам: файл один и тот же от поставки к поставке, а
        содержимое меняется, и держать в памяти прошлое значило бы однажды
        не найти заведённый вчера товар.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, card, "Выгрузка в 1С", "export")
        header.addStretch(1)
        self.catalog_button = self._action(card, "Номенклатура 1С", "catalog",
                                           self.load_catalog)
        self.catalog_button.setToolTip(
            "Выгрузка из 1С: название, код номенклатуры, характеристика и, если "
            "есть, штрихкод")
        header.addWidget(self.catalog_button)
        self.link_button = self._action(card, "Привязать вручную", "link",
                                        self.link_selected)
        self.link_button.setToolTip(
            "Выбрать номенклатуру для строки, которая не сошлась сама "
            "(или двойной щелчок по строке)")
        header.addWidget(self.link_button)
        self.onec_button = self._action(card, "Файл для 1С", "export",
                                        self.save_onec)
        self.onec_button.setObjectName("Primary")
        header.addWidget(self.onec_button)
        body.addLayout(header)

        self.only_scanned_box = QCheckBox("Только сверенные коды", card)
        self.only_scanned_box.setChecked(True)
        self.only_scanned_box.setToolTip(
            "Код из документа, которого не нашлось на товаре, — это вещь, "
            "которая не приехала. Заводить ей штрихкод значит поставить в 1С "
            "на приход то, чего нет")
        self.only_scanned_box.toggled.connect(self._sync_onec_hint)
        body.addWidget(self.only_scanned_box)

        self.onec_hint = Hint("", card)
        body.addWidget(self.onec_hint)
        return card

    def _extra_card(self) -> Card:
        """Коды, которых в документе нет.

        Карточка прячется, пока лишних нет: пустая таблица занимает половину
        экрана и каждый раз заставляет проверить, не пропущено ли в ней что-то.
        """
        card = Card(self)
        body = card.body()

        header = QHBoxLayout()
        header.setSpacing(9)
        header.addWidget(SectionTitle("Лишние коды", card))
        header.addStretch(1)
        body.addLayout(header)

        self.extra = QTableWidget(0, 3, card)
        self.extra.setHorizontalHeaderLabels(["Когда", "Код", "Что не так"])
        self.extra.verticalHeader().setVisible(False)
        self.extra.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.extra.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.extra.setMaximumHeight(150)
        head = self.extra.horizontalHeader()
        head.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        head.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        self.extra.setColumnWidth(2, 280)
        body.addWidget(self.extra)

        self.extra_card = card
        card.setVisible(False)
        return card

    @staticmethod
    def _add_section_title(header: QHBoxLayout, parent: QWidget, title: str, icon: str) -> None:
        label = QLabel(parent)
        label.setPixmap(icons.marking_icon(icon).pixmap(QSize(20, 20), parent.devicePixelRatioF()))
        header.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(SectionTitle(title, parent))

    def _section_header(self, parent: QWidget, title: str, icon: str) -> QHBoxLayout:
        header = QHBoxLayout()
        header.setSpacing(9)
        self._add_section_title(header, parent, title, icon)
        header.addStretch(1)
        return header

    def _action(self, parent: QWidget, title: str, icon: str,
                handler: Callable[[], None]) -> QPushButton:
        button = QPushButton(title, parent)
        button.setIcon(icons.marking_icon(icon))
        button.setIconSize(QSize(18, 18))
        button.clicked.connect(handler)
        return button

    def _icon_action(self, parent: QWidget, tooltip: str, icon: str,
                     handler: Callable[[], None]) -> QPushButton:
        """Кнопка без подписи — для второстепенного, что узнаётся по значку.

        В шапках карточек подписи не помещаются в окне минимальной ширины:
        страница получала горизонтальную прокрутку. Подпись уходит в подсказку.
        """
        button = QPushButton(parent)
        button.setIcon(icons.marking_icon(icon))
        button.setIconSize(QSize(18, 18))
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.clicked.connect(lambda _checked=False: handler())
        return button

    # --- контур и сертификат ----------------------------------------------------

    @property
    def contour(self) -> Contour:
        value = self.contour_box.currentData()
        return Contour.PRODUCTION if value == Contour.PRODUCTION.value else Contour.SANDBOX

    @property
    def thumbprint(self) -> str:
        return str(self.certificate_box.currentData() or "")

    def _restore_choices(self) -> None:
        """Возвращает выбор прошлого запуска. Сертификаты читаются отдельно."""
        index = self.contour_box.findData(self.settings.marking_contour)
        if index >= 0:
            self.contour_box.blockSignals(True)
            self.contour_box.setCurrentIndex(index)
            self.contour_box.blockSignals(False)
        self._load_suz()

    def _on_contour_changed(self) -> None:
        """Смена контура сбрасывает вход.

        Токен выдан для своего контура, и держать его при переключении нельзя:
        иначе следующий запрос ушёл бы в бой с песочничным входом и ответил бы
        отказом, который никак не связан с тем, что сделал пользователь.

        По той же причине перечитываются реквизиты СУЗ: устройство в песочнице и
        устройство в бою — разные, и оставить на экране чужие значит однажды
        заказать коды не в той системе.
        """
        if service.signed_in():
            service.sign_out()
            self.notify("Контур изменён — вход сброшен", ToastKind.INFO)
        self.settings.marking_contour = self.contour.value
        self.settings.save()
        self._load_suz()
        self.reload_orders()
        self._sync_state()

    def _on_certificate_changed(self) -> None:
        """Смена сертификата забывает организацию: она была выбрана для другого."""
        chosen = self.thumbprint
        if chosen and chosen != self.settings.marking_thumbprint:
            self.settings.marking_thumbprint = chosen
            self.settings.marking_inn = ""
            self.settings.marking_organisation = ""
            self.settings.marking_organisations = []
            self.settings.save()
        self._sync_state()

    def reload_certificates(self) -> None:
        """Перечитывает личные сертификаты.

        Делается при каждом открытии вкладки: носитель ключа вставляют и
        вынимают, и список, прочитанный при запуске, к обеду может не иметь
        отношения к тому, что подключено сейчас.
        """
        self._set_busy(True)
        self.session_hint.setText("Читаем личные сертификаты…")
        run_task(
            _load_certificates,
            on_result=self._apply_certificates,
            on_error=self._on_certificates_error,
        )

    def _apply_certificates(self, loaded: tuple[bool, list]) -> None:
        available, found = loaded
        self._crypto_available = available
        self._certificates = list(found)
        self.certificate_box.blockSignals(True)
        self.certificate_box.clear()
        for certificate in self._certificates:
            self.certificate_box.addItem(certificate.title, certificate.thumbprint)
        wanted = self.settings.marking_thumbprint
        if wanted and (index := self.certificate_box.findData(wanted)) >= 0:
            self.certificate_box.setCurrentIndex(index)
        self.certificate_box.blockSignals(False)
        self._set_busy(False)

    def _on_certificates_error(self, message: str) -> None:
        self._crypto_available = False
        self._set_busy(False)
        self.notify(f"Не удалось прочитать сертификаты: {message}", ToastKind.ERROR)

    # --- вход -------------------------------------------------------------------

    def sign_in(self) -> None:
        if not self.thumbprint:
            self.notify("Сначала выберите сертификат", ToastKind.WARNING)
            return
        self._start_sign_in(self.settings.marking_inn,
                            self.settings.marking_organisation)

    def _start_sign_in(self, inn: str, organisation: str) -> None:
        self._set_busy(True)
        self.session_hint.setText(
            "Обращаемся к ключу — КриптоПро может спросить пароль к контейнеру…")
        run_task(
            service.sign_in,
            self.thumbprint, inn, self.contour, organisation,
            on_result=self._on_signed_in,
            on_error=self._on_sign_in_error,
        )

    def _on_signed_in(self, _session) -> None:
        self.settings.marking_thumbprint = self.thumbprint
        self.settings.marking_contour = self.contour.value
        self.settings.save()
        self._set_busy(False)
        # ИНН на вкладке вывода — того, под кем вошли, а не того, что был раньше.
        self.withdrawal_tab.prefill_inn()
        self.sets_tab.prefill_inn()
        self.notify(f"Вход выполнен: {service.current().title}", ToastKind.SUCCESS)
        # Вошли за другую организацию — СУЗ должна работать за неё же, а не за
        # ту, чьи реквизиты остались от прошлого раза.
        self._follow_organisation()
        self.refresh_journal_statuses(silent=True)

    def _on_sign_in_error(self, message: str) -> None:
        self._set_busy(False)
        if service.needs_organisation(message):
            # Сертификат по машиночитаемой доверенности действует за нескольких,
            # и решать за нас система отказывается: «Невозможно однозначно
            # определить под какой организацией выполняется авторизация».
            # Показывать такой текст и останавливаться незачем — спрашиваем.
            self.choose_organisation()
            return
        self.session_hint.setText("Войти не удалось.")
        self.notify(f"Вход в маркировку не выполнен: {message}", ToastKind.ERROR)

    # --- выбор организации ---------------------------------------------------------

    def choose_organisation(self) -> None:
        """Открывает выбор участника оборота, под которым выполняется вход.

        Запомненный список показывается сразу: спрашивать систему заново —
        значит требовать пароль к контейнеру ради того, что уже известно. Кнопка
        «Спросить систему» в окне остаётся на случай, когда список изменился.
        """
        if not self.thumbprint:
            self.notify("Сначала выберите сертификат", ToastKind.WARNING)
            return
        if known := self._saved_organisations():
            self._show_organisations(known)
            return
        self._fetch_organisations()

    def _fetch_organisations(self) -> None:
        self._set_busy(True)
        self.session_hint.setText("Выясняем, за кого действует сертификат…")
        run_task(
            service.organisations,
            self.thumbprint, self.contour,
            on_result=self._show_organisations,
            on_error=self._on_organisations_error,
        )

    def _on_organisations_error(self, message: str) -> None:
        """Список не пришёл — окно всё равно открывается.

        ИНН вводится руками: без него вход невозможен вовсе, а недоступность
        справочника ГИС МТ не должна означать «работать нельзя».
        """
        self._show_organisations([], note=f"Список организаций не пришёл: {message}")

    def _show_organisations(self, found: Sequence[Organisation],
                            note: str = "") -> None:
        self._set_busy(False)
        dialog = OrganisationDialog(
            _merge(found, self._saved_organisations()),
            self.settings.marking_inn, self, note=note)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self.session_hint.setText("Вход отменён.")
            self._sync_state()
            return
        self._remember_organisations(dialog.organisations)
        if dialog.refresh_wanted:
            self._fetch_organisations()
            return
        if (chosen := dialog.chosen) is None:
            return
        self.settings.marking_inn = chosen.inn
        self.settings.marking_organisation = chosen.name
        self.settings.save()
        self._start_sign_in(chosen.inn, chosen.name)

    def _saved_organisations(self) -> list[Organisation]:
        return [Organisation(inn=item.get("inn", ""), name=item.get("name", ""))
                for item in self.settings.marking_organisations
                if item.get("inn")]

    def _remember_organisations(self, known: Sequence[Organisation]) -> None:
        self.settings.marking_organisations = [
            {"inn": item.inn, "name": item.name} for item in known if item.inn]
        self.settings.save()

    def sign_out(self) -> None:
        service.sign_out()
        self.notify("Выход из системы маркировки выполнен", ToastKind.INFO)
        self._sync_state()

    # --- СУЗ -----------------------------------------------------------------------

    @property
    def suz_credentials(self) -> Credentials:
        """Что сейчас в полях. Пробелы обрезает ядро — здесь берётся как набрано."""
        return Credentials(
            oms_id=self.oms_edit.text(),
            connection_id=self.connection_edit.text(),
            token=self.token_edit.text(),
            host=self.suz_host_edit.text(),
        )

    def _load_suz(self) -> None:
        """Показывает реквизиты выбранного контура и ставит его адрес.

        Сигналы полей глушатся: подстановка сохранённого — не правка, и
        подсказка «сохраните изменения» после неё была бы неправдой.
        """
        service.restore_suz()
        saved = service.suz_credentials(self.contour)
        for field, value in ((self.oms_edit, saved.oms_id),
                             (self.connection_edit, saved.connection_id),
                             (self.token_edit, saved.token),
                             (self.suz_host_edit, saved.host)):
            field.blockSignals(True)
            field.setText(value)
            field.blockSignals(False)
        self._suz_answer = ""
        self._reload_suz_profiles()
        # Настроенное соединение не нужно держать развёрнутым: поля нужны один
        # раз, а место — каждый день. Ненастроенное — наоборот, показано сразу.
        self._set_suz_open(not saved.stripped().filled)
        self._sync_suz_hint()
        # Заказы относились к прежнему набору реквизитов. Перечитать их здесь
        # нельзя — сюда заходят и при сборке вкладки, до всякой сети, — а
        # оставить чужие на экране тем более: за них отвечала другая станция.
        self._orders = []
        self.orders.setRowCount(0)
        self._sync_orders_hint()

    def _toggle_suz(self) -> None:
        self._set_suz_open(self.suz_form.isHidden())

    def _set_suz_open(self, shown: bool) -> None:
        """Показывает или прячет поля реквизитов. Подсказка под ними остаётся."""
        self.suz_form.setVisible(shown)
        self.suz_toggle.setText("Скрыть реквизиты" if shown else "Реквизиты")

    def _on_token_shown(self, shown: bool) -> None:
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Normal if shown
                                    else QLineEdit.EchoMode.Password)

    def save_suz(self) -> None:
        saved = self._store_suz(self.suz_credentials)
        self._show_suz(saved)
        if gaps := saved.missing:
            self.notify(f"Сохранено, но не хватает: {', '.join(gaps)}",
                        ToastKind.WARNING)
            return
        self.notify(f"Реквизиты СУЗ сохранены · {self.contour.title}",
                    ToastKind.SUCCESS)

    def sign_in_suz(self) -> None:
        """Берёт токен у самой СУЗ по сертификату, выбранному выше.

        Это ответ на «токен из другой программы не подходит»: он и не должен
        подходить — он выдан её устройству. Свой добывается той же подписью,
        которой входят в ГИС МТ.
        """
        if not self.thumbprint:
            self.notify("Сначала выберите сертификат", ToastKind.WARNING)
            return
        self._set_busy(True)
        self.suz_hint.setText(
            "Обращаемся к ключу — КриптоПро может спросить пароль к контейнеру…")
        run_task(
            service.suz_sign_in,
            self.suz_credentials, self.thumbprint, self.settings.marking_inn,
            self.contour,
            on_result=self._on_suz_token,
            on_error=self._on_suz_error,
        )

    def _on_suz_token(self, credentials: Credentials) -> None:
        """Полученный токен сразу сохраняется и сразу проверяется.

        Проверка следом — не лишний запрос: токен, который подошёл к входу,
        мог быть выдан участнику, а не той станции, чей ОМС ID вписан. Узнать
        это лучше сейчас, чем на первом заказе.
        """
        self._suz_answer = ""
        self._set_busy(False)
        self._show_suz(self._store_suz(credentials))
        self.notify("Токен СУЗ получен по сертификату", ToastKind.SUCCESS)
        if credentials.filled:
            self.check_suz()

    def check_suz(self) -> None:
        """Спрашивает СУЗ, принимает ли она эти реквизиты.

        Обращение к сети — значит, фоновая задача: до ответа проходят секунды, и
        всё это время окно не должно казаться повисшим.
        """
        self._set_busy(True)
        self.suz_hint.setText("Спрашиваем СУЗ, принимает ли она эти реквизиты…")
        run_task(
            service.check_suz,
            self.suz_credentials, self.contour, self.thumbprint,
            self.settings.marking_inn,
            on_result=self._on_suz_checked,
            on_error=self._on_suz_error,
        )

    def _on_suz_checked(self, outcome: tuple) -> None:
        """Удачная проверка заодно сохраняет: проверяли именно эти значения.

        Заставлять после удачной проверки нажать ещё и «Сохранить» — верный
        способ получить настроенное соединение, которое не переживёт перезапуск.
        """
        answer, credentials = outcome
        # Ответ запоминается до снятия занятости: подсказка перерисовывается
        # уже с ним, иначе на экране осталось бы «спрашиваем СУЗ…».
        self._suz_answer = answer
        self._set_busy(False)
        # Сохраняются те реквизиты, с которыми получилось: токен мог обновиться
        # по дороге, и записать поверх него набранное в поле значило бы вернуть
        # протухший.
        renewed = credentials.token != self.suz_credentials.stripped().token
        self._show_suz(self._store_suz(credentials))
        self._set_suz_open(False)
        self.notify(
            f"{answer} · токен обновлён по сертификату" if renewed
            else f"{answer} · реквизиты сохранены", ToastKind.SUCCESS)
        # Связь есть — значит и заказы теперь можно прочитать.
        self.reload_orders()

    def _on_suz_error(self, message: str) -> None:
        self._suz_answer = ""
        self._set_busy(False)
        self.suz_hint.setText(f"Связи с СУЗ нет: {message}")
        self.suz_hint.setStyleSheet(f"color: {Palette.DANGER};")
        self.notify(f"СУЗ не ответила: {message}", ToastKind.ERROR)

    def forget_suz(self) -> None:
        """Забывает действующие реквизиты и профиль, под которым они записаны."""
        name = self.suz_profile_box.currentText().strip()
        service.forget_suz(self.contour)
        if name:
            service.forget_suz_profile(name, self.contour)
        self._load_suz()
        self.notify(f"Реквизиты СУЗ забыты · {self.contour.title}", ToastKind.INFO)

    # --- профили СУЗ -----------------------------------------------------------------

    def _suz_profile_name(self, credentials: Credentials) -> str:
        """Название для сохраняемого профиля: вписанное, иначе организация, иначе ОМС."""
        typed = " ".join(self.suz_profile_box.currentText().split())
        if typed:
            return typed
        if self.settings.marking_organisation.strip():
            return self.settings.marking_organisation.strip()
        if self.settings.marking_inn.strip():
            return f"ИНН {self.settings.marking_inn.strip()}"
        return f"ОМС {credentials.oms_id[:8]}"

    def _store_suz(self, credentials: Credentials) -> Credentials:
        """Сохраняет действующие реквизиты и записывает их профилем организации."""
        saved = service.save_suz(credentials, self.contour)
        if saved.oms_id:
            inn, organisation = self._login_organisation()
            service.save_suz_profile(
                self._suz_profile_name(saved), saved, self.contour,
                inn=inn, organisation=organisation)
            self._reload_suz_profiles()
        return saved

    def _login_organisation(self) -> tuple[str, str]:
        """ИНН и название организации: вошедшей, иначе выбранной для входа.

        Вход по сертификату одной организации обходится без выбора из списка, и
        тогда ИНН есть только у самой сессии — а профиль должен его помнить,
        иначе при следующем входе его не найти.
        """
        if service.signed_in():
            current = service.current()
            if current.inn:
                return current.inn, (current.organisation
                                     or self.settings.marking_organisation)
        return self.settings.marking_inn, self.settings.marking_organisation

    def _reload_suz_profiles(self) -> None:
        """Список профилей этого контура; в поле — профиль действующих реквизитов."""
        profiles = service.suz_profiles(self.contour)
        active = service.suz_credentials(self.contour).oms_id
        box = self.suz_profile_box
        box.blockSignals(True)
        box.clear()
        for profile in profiles:
            box.addItem(profile.name, profile.name)
        current = next((profile.name for profile in profiles
                        if active and profile.credentials.oms_id == active), "")
        box.setCurrentIndex(box.findData(current) if current else -1)
        if not current:
            box.setEditText("")
        box.blockSignals(False)
        if hasattr(self, "identity_badge"):
            self._sync_identity()

    def _follow_organisation(self) -> None:
        """После входа переключает СУЗ на профиль вошедшей организации — по ИНН.

        Профиля нет — реквизиты не трогаются, но об этом говорится прямо: заказ
        кодов от чужого имени хуже, чем заказ, который не удался.
        """
        inn = (service.current().inn or "").strip()
        if not inn:
            return
        profiles = service.suz_profiles(self.contour)
        active = service.suz_credentials(self.contour).stripped()
        match = next((item for item in profiles if item.inn == inn), None)
        if match is None:
            if active.oms_id:
                self.notify(
                    f"Для ИНН {inn} нет профиля СУЗ: действуют реквизиты прежней "
                    "организации. Впишите реквизиты этой и нажмите «Сохранить».",
                    ToastKind.WARNING)
            return
        if active.oms_id == match.credentials.oms_id:
            return
        self._keep_active_suz(profiles, active)
        if service.use_suz_profile(match.name, self.contour) is None:
            return
        self._load_suz()
        self.notify(f"СУЗ переключена на профиль «{match.name}» · ИНН {inn}",
                    ToastKind.INFO)
        self.reload_orders()
        self._sync_state()

    def _keep_active_suz(self, profiles: list, active: Credentials) -> None:
        """Реквизиты без профиля перед заменой записываются профилем.

        Они могли быть вписаны до появления профилей и нигде больше не лежат:
        молча затереть их — значит заставить вписывать токен и ОМС ID заново.
        """
        if not active.oms_id or any(
                item.credentials.oms_id == active.oms_id for item in profiles):
            return
        service.save_suz_profile(f"Прежние реквизиты (ОМС {active.oms_id[:8]})",
                                 active, self.contour)

    def _use_suz_profile(self, index: int) -> None:
        """Выбран профиль: его реквизиты становятся действующими — одним действием."""
        name = self.suz_profile_box.itemData(index)
        self._keep_active_suz(service.suz_profiles(self.contour),
                              service.suz_credentials(self.contour).stripped())
        profile = service.use_suz_profile(str(name or ""), self.contour)
        if profile is None:
            return
        # Токен по сертификату запрашивается за участника — того, чей профиль.
        self.settings.marking_inn = profile.inn
        self.settings.marking_organisation = profile.organisation
        self.settings.save()
        self._load_suz()
        self.notify(
            f"Профиль СУЗ: {profile.name}"
            + (f" · ИНН {profile.inn}" if profile.inn else ""), ToastKind.SUCCESS)
        self.reload_orders()
        self._sync_state()

    # --- новый заказ ------------------------------------------------------------------

    def new_order(self) -> None:
        """Открывает окно заказа. Само окно ничего не отправляет."""
        if not self.suz_credentials.stripped().filled:
            self.notify("Сначала настройте соединение с СУЗ", ToastKind.WARNING)
            return
        # Контактным лицом заказа по умолчанию идёт владелец выбранного
        # сертификата: это он и есть, а набирать своё имя руками — лишнее действие.
        owner = next((item.owner for item in self._certificates
                      if item.thumbprint == self.thumbprint),
                     self._certificates[0].owner if self._certificates else "")
        dialog = OrderDialog(self._orders, bool(self.thumbprint), owner, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.create_order(dialog.request)

    def create_order(self, request: "orders_module.Request") -> None:
        """Заводит заказ — единственная здесь операция, которая тратит деньги.

        Подтверждение спрашивается всегда, даже в песочнице: привычка нажимать
        не глядя вырабатывается там, а срабатывает в бою.
        """
        if problems := request.problems:
            self.notify(f"Заказ не отправлен: {problems[0]}", ToastKind.WARNING)
            return
        if not self.thumbprint:
            # Заказ подписывается, и сказать об этом нужно до подтверждения, а
            # не после отказа СУЗ.
            self.notify("Заказ подписывается — выберите сертификат на вкладке "
                        "«Проверка кодов»", ToastKind.WARNING)
            return
        if OrderConfirmDialog(request, self.contour, self).exec() != \
                QDialog.DialogCode.Accepted:
            return
        self._set_busy(True)
        self.order_hint.setStyleSheet("")
        self.order_hint.setText("Отправляем заказ в «Честный ЗНАК»…")
        run_task(
            service.create_suz_order,
            request, self.suz_credentials, self.contour, self.thumbprint,
            self.settings.marking_inn,
            on_result=self._on_order_created,
            on_error=self._on_order_error,
        )

    def _on_order_created(self, outcome: tuple) -> None:
        order_id, credentials = outcome
        self._set_busy(False)
        self._show_suz(service.save_suz(credentials, self.contour))
        self.order_hint.setStyleSheet("")
        self.order_hint.setText(f"Заказ создан: {order_id}")
        self.notify(f"Заказ кодов создан: {order_id}", ToastKind.SUCCESS)
        self.reload_orders()

    def _on_order_error(self, message: str) -> None:
        self._set_busy(False)
        self.order_hint.setText(message)
        self.order_hint.setStyleSheet(f"color: {Palette.DANGER};")
        self.notify(f"Заказ не создан: {message}", ToastKind.ERROR)
        # Список обновляется в любом случае: если связь оборвалась, заказ мог
        # быть создан, и увидеть это нужно до того, как захочется повторить.
        self.reload_orders()

    def reload_orders(self) -> None:
        """Перечитывает заказы. Чтение — ничего не создаёт и кодов не тратит."""
        credentials = self.suz_credentials.stripped()
        if not credentials.filled:
            self._orders = []
            self.orders.setRowCount(0)
            self._sync_orders_hint()
            return
        self.orders_button.setEnabled(False)
        self.orders_hint.setText("Спрашиваем СУЗ о заказах…")
        run_task(
            service.suz_orders,
            credentials, self.contour, self.thumbprint, self.settings.marking_inn,
            on_result=self._fill_orders,
            on_error=self._on_orders_error,
        )

    def _fill_orders(self, outcome: tuple) -> None:
        found, credentials = outcome
        if credentials.token != self.suz_credentials.stripped().token:
            # Токен обновился по дороге. Показать старый в поле — значит
            # предложить человеку вернуть протухший, нажав «Сохранить».
            self._show_suz(credentials)
            self.notify("Токен СУЗ обновлён по сертификату", ToastKind.INFO)
        hidden = orders_module.archived_ids(
            self.contour, self.suz_credentials.stripped().oms_id)
        self._orders = [order for order in found
                        if self.show_archived_orders.isChecked() or order.id not in hidden]
        self.orders.setRowCount(len(self._orders))
        for row, order in enumerate(self._orders):
            when = f"{order.created_at:%d.%m.%Y}" if order.created_at else "—"
            state = (f"{order.title}: {order.declined}" if order.declined
                     else order.title)
            cells = (order.id, when, state,
                     str(order.products), str(order.passed), str(order.left))
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if column in (3, 4, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                self.orders.setItem(row, column, cell)
            if not order.known:
                # Незнакомое состояние показано дословно — пусть будет видно,
                # что перевода ему не нашлось.
                self.orders.item(row, 2).setForeground(QColor(Palette.WARNING))
            if order.expiring:
                # Коды в просроченном буфере ещё числятся, а забрать их уже
                # нельзя. Показать их числом без оговорки — обмануть.
                self.orders.item(row, 5).setForeground(QColor(Palette.DANGER))
        self.orders_button.setEnabled(True)
        self._sync_order_buttons()
        self._sync_orders_hint()

    def _on_orders_error(self, message: str) -> None:
        self.orders_button.setEnabled(True)
        self.orders_hint.setText(f"Заказы не прочитаны: {message}")
        self.orders_hint.setStyleSheet(f"color: {Palette.DANGER};")

    def _sync_orders_hint(self) -> None:
        self.orders_hint.setStyleSheet("")
        # Порядок проверок важен: заказы на экране отменяют совет настроить
        # соединение — оно очевидно настроено, раз они прочитаны.
        if not self._orders and not service.suz_ready(self.contour) \
                and not self.suz_credentials.filled:
            self.orders_hint.setText(
                "Заказы читаются из СУЗ — сначала настройте соединение выше.")
            return
        if not self._orders:
            self.orders_hint.setText(
                "Заказов нет. Чтение ничего не создаёт и кодов не тратит — "
                "обновлять можно сколько угодно.")
            return
        left = sum(order.left for order in self._orders)
        tail = ("" if service.ORDERING_READY else
                " Создание заказа пока не подключено — здесь только чтение.")
        if expired := sum(1 for order in self._orders if order.expiring):
            # Про просроченные буферы молчать нельзя: коды в них числятся, а
            # забрать их уже нельзя.
            self.orders_hint.setStyleSheet(f"color: {Palette.WARNING};")
            tail = (f" Заказов с просроченным буфером: {expired} — числящиеся в "
                    "них коды забрать уже нельзя." + tail)
        self.orders_hint.setText(
            f"Заказов: {len(self._orders)} · кодов доступно к получению: {left}."
            f"{tail}")

    # --- получение кодов, печать, ввод в оборот ---------------------------------------

    def _selected_order(self):
        row = self.orders.currentRow()
        return self._orders[row] if 0 <= row < len(self._orders) else None

    def _selected_orders(self) -> list:
        """Все выбранные заказы в порядке списка."""
        rows = sorted({index.row() for index in self.orders.selectionModel()
                       .selectedRows()}) if self.orders.selectionModel() else []
        return [self._orders[row] for row in rows if 0 <= row < len(self._orders)]

    def _one_order(self):
        """Заказ для получения или восстановления: тут нужен ровно один."""
        if len(self._selected_orders()) > 1:
            self.notify("Выберите один заказ: коды получают по одному",
                        ToastKind.WARNING)
            return None
        order = self._selected_order()
        if order is None:
            self.notify("Выберите заказ в списке", ToastKind.WARNING)
        return order

    def _adopt_credentials(self, credentials: Credentials) -> None:
        """Токен мог обновиться по дороге — в поле должен лежать настоящий."""
        if credentials.token != self.suz_credentials.stripped().token:
            self._show_suz(credentials)
            self.notify("Токен СУЗ обновлён по сертификату", ToastKind.INFO)

    def fetch_codes(self) -> None:
        """Забирает коды из буфера выбранного заказа.

        Сначала читаются названия и ТН ВЭД товаров — это ничего не расходует, —
        и только потом человеку предлагается решение, которое нельзя отменить.
        """
        order = self._one_order()
        if order is None:
            return
        if not any(buffer.left > 0 for buffer in order.buffers):
            self.notify("В выбранном заказе нет кодов для получения",
                        ToastKind.WARNING)
            return
        if not self.suz_credentials.stripped().filled:
            self.notify("Сначала настройте соединение с СУЗ", ToastKind.WARNING)
            return
        self._set_busy(True)
        self.orders_hint.setText("Читаем сведения о товарах заказа…")
        run_task(
            service.suz_product_info,
            self.suz_credentials, order.id, self.contour, self.thumbprint,
            self.settings.marking_inn,
            on_result=lambda outcome: self._ask_fetch(order, outcome),
            on_error=self._on_fetch_error,
        )

    def _ask_fetch(self, order, outcome: tuple) -> None:
        products, credentials = outcome
        self._set_busy(False)
        self._adopt_credentials(credentials)
        self._sync_orders_hint()
        if sum(buffer.left > 0 for buffer in order.buffers) > 1:
            dialog = BulkIssueDialog(order, products, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            self._set_busy(True)
            self.orders_hint.setText("Получаем выбранные товары и сохраняем блоки…")
            run_task(bulk_issue.fetch, self.suz_credentials, order, dialog.requests,
                     self.contour, self.thumbprint, self.settings.marking_inn,
                     on_progress=lambda done, total: self.orders_hint.setText(
                         f"Получено товаров: {done} из {total}. Блоки сохранены на диск."),
                     on_result=self._on_bulk_fetched, on_error=self._on_fetch_error)
            return
        dialog = IssueDialog(order, products, self.contour, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._set_busy(True)
        self.orders_hint.setText("Получаем коды и сохраняем их на диск…")
        cis_type = _order_cis_type(order, dialog.gtin)
        extra = {"cis_type": cis_type} if cis_type else {}
        run_task(
            service.fetch_suz_codes,
            self.suz_credentials, order.id, dialog.gtin, dialog.count,
            self.contour, self.thumbprint, self.settings.marking_inn,
            product=dialog.product, product_group=order.product_group,
            release_method=_order_release_method(order), **extra,
            on_result=self._on_codes_fetched,
            on_error=self._on_fetch_error,
        )

    def _on_codes_fetched(self, outcome: tuple) -> None:
        batch, credentials = outcome
        self._set_busy(False)
        self._adopt_credentials(credentials)
        self.reload_batches(select=batch.id)
        self.reload_orders()
        self.order_tabs.setCurrentIndex(1)
        self.notify(f"Получено кодов: {batch.total}. Сохранены на диск: "
                    f"{issue_module.folder()}", ToastKind.SUCCESS)

    def _on_bulk_fetched(self, outcome):
        batches, credentials, error = outcome
        self._set_busy(False)
        self._adopt_credentials(credentials)
        self.reload_batches()
        self.reload_orders()
        self.order_tabs.setCurrentIndex(1)
        message = f"Сохранено блоков: {len(batches)}, кодов: {sum(b.total for b in batches)}."
        if error:
            message += f" Получение остановлено: {error}. Проверьте заказ перед повтором."
        self.notify(message, ToastKind.WARNING if error else ToastKind.SUCCESS)

    def show_batch_statuses(self):
        rows = sorted({i.row() for i in self.batches.selectionModel().selectedRows()})
        batches = [self._batches[row] for row in rows]
        if not batches or any(batch.contour != self.contour.value for batch in batches):
            self.notify("Выберите блоки текущего контура для проверки статусов.", ToastKind.WARNING)
            return
        dialog = CodeStatusDialog(batches, self.contour, self)
        dialog.load()
        dialog.exec()

    def _on_fetch_error(self, message: str) -> None:
        self._set_busy(False)
        self._sync_orders_hint()
        self.notify(f"Коды не получены: {message}", ToastKind.ERROR)
        # Если связь оборвалась на выдаче, блок мог уйти — показать актуальное.
        self.reload_batches()
        self.reload_orders()

    def _sync_close_button(self) -> None:
        closable = [order for order in self._selected_orders() if order.closable]
        self.close_order_button.setEnabled(bool(closable) and not self._busy)
        self.close_order_button.setText(
            f"Закрыть заказы ({len(closable)})…" if len(closable) > 1
            else "Закрыть заказ…")

    def _sync_order_buttons(self) -> None:
        self._sync_close_button()
        selected = self._selected_orders()
        declined = [order for order in selected if order.status.upper() == "DECLINED"]
        self.archive_order_button.setEnabled(bool(declined) and not self._busy)
        hidden = orders_module.archived_ids(
            self.contour, self.suz_credentials.stripped().oms_id)
        restoring = bool(declined) and all(order.id in hidden for order in declined)
        self.archive_order_button.setText(
            ("Вернуть в список" if restoring else "Убрать отклонённый")
            if len(declined) <= 1 else
            (f"Вернуть в список ({len(declined)})" if restoring else
             f"Убрать отклонённые ({len(declined)})"))

    def archive_order(self) -> None:
        """Скрывает уже отклонённые заказы только на этом компьютере."""
        declined = [order for order in self._selected_orders()
                    if order.status.upper() == "DECLINED"]
        if not declined:
            self.notify("Выберите отклонённый заказ", ToastKind.WARNING)
            return
        hidden = orders_module.archived_ids(
            self.contour, self.suz_credentials.stripped().oms_id)
        restoring = all(order.id in hidden for order in declined)
        try:
            orders_module.archive(
                self.contour, self.suz_credentials.stripped().oms_id,
                [order.id for order in declined], hidden=not restoring)
        except OSError as error:
            self.notify(f"Не удалось скрыть заказы: {error}", ToastKind.ERROR)
            return
        self.notify((f"Возвращено в список: {len(declined)}" if restoring else
                     f"Убрано из списка на этом компьютере: {len(declined)}. "
                     "В СУЗ заказы остаются отклонёнными."), ToastKind.INFO)
        self.reload_orders()

    def close_order(self) -> None:
        """Закрывает выбранные заказы с полученными кодами или ошибкой СУЗ.

        Закрытие необратимо, а потерянный после него блок не вернуть, поэтому
        перед вопросом сверяется, всё ли выданное лежит на этом компьютере.
        Заказов может быть много: вопрос один на всех, а закрываются они по
        очереди, и отказ по одному не останавливает остальные.
        """
        chosen = self._selected_orders()
        if not chosen:
            self.notify("Выберите заказ в списке", ToastKind.WARNING)
            return
        closable = [order for order in chosen if order.closable]
        if not closable:
            self.notify("Закрыть можно открытый заказ с полученными кодами или "
                        "ошибкой СУЗ", ToastKind.WARNING)
            return
        if not self.thumbprint:
            self.notify("Закрытие подписывается — выберите сертификат на вкладке "
                        "«Проверка кодов»", ToastKind.WARNING)
            return
        if not self.suz_credentials.stripped().filled:
            self.notify("Сначала настройте соединение с СУЗ", ToastKind.WARNING)
            return

        shown = 8
        lines = [f"{self.contour.title}. Заказов к закрытию: {len(closable)}, "
                 f"получено кодов: {sum(order.passed for order in closable)}.",
                 "\n".join(f"· {order.id} — получено {order.passed}"
                           for order in closable[:shown])]
        if len(closable) > shown:
            lines[-1] += f"\n· …и ещё {len(closable) - shown}"
        if skipped := len(chosen) - len(closable):
            lines.append(f"\nПропущено {skipped}: заказ уже закрыт или кодов по "
                         "нему не получали и ошибки СУЗ нет.")
        failed_orders = [order for order in closable if order.has_error]
        if failed_orders:
            lines.append(f"\nЗаказов с ошибкой СУЗ: {len(failed_orders)}. "
                         "После закрытия их нельзя будет продолжить; для "
                         "получения кодов потребуется новый заказ.")
        unsaved = [order for order in closable
                   if issue_module.stored_for(order.id) < order.passed]
        if unsaved:
            lines.append(
                f"\nВНИМАНИЕ: у заказов без полного набора кодов на этом "
                f"компьютере ({', '.join(order.id for order in unsaved[:shown])}"
                f"{'…' if len(unsaved) > shown else ''}) выданное не всё "
                "сохранено: сохранено "
                f"{sum(issue_module.stored_for(order.id) for order in unsaved)} из "
                f"{sum(order.passed for order in unsaved)}. Остальные после "
                "закрытия вернуть будет нельзя — сначала нажмите «Восстановить».")
        if left := sum(order.left for order in closable):
            lines.append(
                f"\nВ буфере ещё {left} кодов, которые вы не забирали. "
                "После закрытия они пропадут.")
        lines.append("\nЗакрытие нельзя отменить.")
        confirm = QMessageBox(self)
        confirm.setWindowTitle("Закрыть заказы" if len(closable) > 1
                               else "Закрыть заказ")
        confirm.setIcon(QMessageBox.Icon.Warning)
        confirm.setText("Закрыть заказы кодов?" if len(closable) > 1
                        else "Закрыть заказ кодов?")
        confirm.setInformativeText("\n".join(lines))
        yes = confirm.addButton(
            f"Закрыть ({len(closable)})" if len(closable) > 1 else "Закрыть заказ",
            QMessageBox.ButtonRole.DestructiveRole)
        cancel = confirm.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() is not yes:
            return

        self._set_busy(True)
        self.orders_hint.setStyleSheet("")
        self.orders_hint.setText(
            "Закрываем заказы — КриптоПро может спросить пароль…"
            if len(closable) > 1 else
            "Закрываем заказ — КриптоПро может спросить пароль…")
        run_task(
            service.close_suz_orders,
            self.suz_credentials, [order.id for order in closable], self.contour,
            self.thumbprint, self.settings.marking_inn,
            on_result=self._on_orders_closed,
            on_error=self._on_close_error,
        )

    def _on_orders_closed(self, outcome: tuple) -> None:
        results, credentials = outcome
        self._set_busy(False)
        self._adopt_credentials(credentials)
        failed = [(order_id, error) for order_id, error in results if error]
        closed = len(results) - len(failed)
        if closed:
            self.notify("Заказ закрыт" if closed == 1
                        else f"Закрыто заказов: {closed}", ToastKind.SUCCESS)
        self.reload_orders()
        if failed:
            # Список перечитывается, и подсказка под ним переписывается сводкой;
            # про отказы же молчать нельзя — они остаются в уведомлении.
            details = "; ".join(f"{order_id}: {error}" for order_id, error in failed)
            self.notify(f"Не закрыто заказов: {len(failed)} из {len(results)}. "
                        f"{details}", ToastKind.ERROR)

    def _on_close_error(self, message: str) -> None:
        self._set_busy(False)
        self.orders_hint.setText(f"Заказ не закрыт: {message}")
        self.orders_hint.setStyleSheet(f"color: {Palette.DANGER};")
        self.notify(f"Заказ не закрыт: {message}", ToastKind.ERROR)
        # Если связь оборвалась, заказ мог закрыться — показать актуальное.
        self.reload_orders()

    def recover_codes(self) -> None:
        """Возвращает блоки, которые СУЗ выдала, а здесь их нет."""
        order = self._one_order()
        if order is None:
            return
        gtins = [buffer.gtin for buffer in order.buffers
                 if buffer.gtin and buffer.passed > 0]
        if not gtins:
            self.notify("Из этого заказа коды ещё не выдавались — восстанавливать "
                        "нечего", ToastKind.INFO)
            return
        self._set_busy(True)
        self.orders_hint.setText("Ищем выданные блоки, которых нет на этом компьютере…")
        run_task(
            service.recover_order_codes,
            self.suz_credentials, order.id, gtins, self.contour, self.thumbprint,
            self.settings.marking_inn,
            product_group=order.product_group,
            release_method=_order_release_method(order),
            cis_type=_order_cis_type(order, gtins[0]) if len(gtins) == 1 else "",
            on_result=self._on_codes_recovered,
            on_error=self._on_recover_error,
        )

    def _on_codes_recovered(self, outcome: tuple) -> None:
        restored, credentials = outcome
        self._set_busy(False)
        self._adopt_credentials(credentials)
        self._sync_orders_hint()
        self.reload_batches(select=restored[0].id if restored else "")
        if restored:
            self.order_tabs.setCurrentIndex(1)
            self.notify(f"Восстановлено блоков: {len(restored)} · кодов: "
                        f"{sum(batch.total for batch in restored)}",
                        ToastKind.SUCCESS)
        else:
            self.notify("Все выданные блоки уже сохранены на этом компьютере",
                        ToastKind.INFO)

    def _on_recover_error(self, message: str) -> None:
        self._set_busy(False)
        self._sync_orders_hint()
        self.notify(
            f"Блоки не восстановлены: {message}. Вернуть можно только пока заказ "
            "не закрыт и коды первый раз забирались через API.", ToastKind.ERROR)

    def reload_batches(self, select: str = "") -> None:
        """Перечитывает сохранённые блоки с диска."""
        chosen = self._selected_batch() if not select else None
        current = select or (chosen.id if chosen else "")
        self._batches = issue_module.saved()
        self.batches.setRowCount(len(self._batches))
        for row, batch in enumerate(self._batches):
            stamp = issue_module.parse_stamp(batch.created)
            when = f"{stamp:%d.%m.%Y %H:%M}" if stamp else "—"
            product = f"{batch.name} · {batch.gtin}" if batch.name else batch.gtin
            done = f"{batch.printed_count} из {batch.total}"
            introduced = _introduced_text(batch)
            application_status = application_module.STATUS_TITLES.get(
                batch.application_status, batch.application_status or "—")
            for column, text in enumerate((when, product, str(batch.total), done,
                                           introduced, application_status)):
                cell = QTableWidgetItem(text)
                if column in (2, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                self.batches.setItem(row, column, cell)
            if batch.printed_count >= batch.total:
                self.batches.item(row, 3).setForeground(QColor(Palette.SUCCESS))
            elif batch.printed_count:
                self.batches.item(row, 3).setForeground(QColor(Palette.WARNING))
            if batch.id == current:
                self.batches.selectRow(row)
        self._sync_batches_hint()

    def _selected_batch(self):
        if len(self.batches.selectionModel().selectedRows()) > 1:
            return None
        row = self.batches.currentRow()
        return self._batches[row] if 0 <= row < len(self._batches) else None

    def _sync_batches_hint(self) -> None:
        batch = self._selected_batch()
        selected = self.batches.selectionModel().selectedRows()
        self.batch_sets_button.setEnabled(bool(selected) and not self._busy)
        self.batch_application_button.setEnabled(batch is not None and not self._busy)
        retry = bool(batch and batch.application_status in application_module.RETRYABLE
                     and application_module.can_submit(batch))
        self.batch_application_button.setText("Повторить нанесение…" if retry else "Нанесение…")
        self.batch_application_status_button.setEnabled(
            bool(batch and (batch.application_report_id or
                            batch.application_status in ("SENDING", "UNKNOWN")))
            and not self._busy)
        self.batch_delete_button.setEnabled(batch is not None and not self._busy)
        if not self._batches:
            self.batches_hint.setText(
                "Блоков нет. Выберите заказ на соседней вкладке и нажмите «Получить "
                "коды…» — они сохранятся на диск и появятся здесь.")
            return
        if batch is None:
            self.batches_hint.setText(
                f"Блоков: {len(self._batches)}. Выберите несколько строк с Ctrl или Shift "
                "для общей очереди печати. Для ввода в оборот выберите один блок.")
            return
        tail = (" Напечатано не всё — «Печать…» продолжит с первой ненапечатанной."
                if 0 < batch.printed_count < batch.total else "")
        if batch.application_status in application_module.FAILED and batch.application_error:
            tail += f" Причина ошибки: {batch.application_error}."
        if retry:
            tail += " После устранения причины нажмите «Повторить нанесение…»."
        self.batches_hint.setText(
            f"Выбран блок на {batch.total} кодов, напечатано {batch.printed_count}."
            f"{tail}")

    def send_set_application(self) -> None:
        """Подтверждает физическое нанесение и проверяет КИН перед отчётом СУЗ."""
        if self._busy:
            return
        chosen = self._selected_batch()
        batch = issue_module.load(chosen.id) if chosen else None
        if batch is None:
            self.notify("Выберите один сохранённый блок КИН", ToastKind.WARNING)
            return
        if not application_module.can_submit(batch):
            self.notify(
                "Для блока уже начата подача отчёта. Проверьте его статус в СУЗ; "
                "повторная отправка может создать второй отчёт.", ToastKind.WARNING)
            return
        if batch.contour != self.contour.value or not same_group(batch.product_group, "cosmetics"):
            self.notify("Выберите блок наборов косметики текущего контура", ToastKind.WARNING)
            return
        if not self.suz_credentials.stripped().filled or not self.thumbprint:
            self.notify("Для отчёта нужны реквизиты СУЗ и сертификат", ToastKind.WARNING)
            return
        if not service.signed_in() or service.current().contour != self.contour:
            self.notify("Войдите по сертификату для проверки кодов перед отчётом", ToastKind.WARNING)
            return
        try:
            # Тип SET подтверждаем ответом ЧЗ, а не метаданными старого заказа.
            if not 1 <= batch.total <= application_module.MAX_CODES:
                raise ValueError("В одном отчёте должно быть от 1 до 30 000 КИН.")
            parsed = [codes_module.parse(code) for code in batch.codes]
            if any(not item.valid or not item.full for item in parsed):
                raise ValueError("В блоке нет полных кодов с проверочной частью.")
        except ValueError as error:
            self.notify(str(error), ToastKind.WARNING)
            return

        confirm = QMessageBox(self)
        confirm.setWindowTitle("Отчёт о нанесении КИН")
        confirm.setIcon(QMessageBox.Icon.Warning)
        confirm.setText("Коды физически нанесены на наборы?")
        action = "повторно отправит" if batch.application_status else "отправит"
        confirm.setInformativeText(
            f"После подтверждения программа проверит {batch.total} КИН и {action} "
            "подписанный отчёт в СУЗ. Отправку нельзя отменить.")
        yes = confirm.addButton("Нанесены — продолжить", QMessageBox.ButtonRole.AcceptRole)
        cancel = confirm.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() is not yes:
            return
        self._set_busy(True)
        self.batches_hint.setText("Проверяем КИН набора в ЧЗ перед отчётом…")
        run_task(
            service.check, batch.codes, contour=self.contour, use_cache=False,
            on_result=lambda infos: self._on_application_checked(batch, infos),
            on_error=self._on_application_precheck_error,
        )

    def _on_application_precheck_error(self, message: str) -> None:
        self._set_busy(False)
        self.batches_hint.setText(f"Отчёт не отправлен: {message}")
        self.notify(f"Проверка КИН не удалась: {message}", ToastKind.ERROR)

    def _on_application_checked(self, checked_batch: issue_module.Batch,
                                infos: list[CodeInfo]) -> None:
        batch_id = checked_batch.id
        batch = issue_module.load(batch_id)
        if batch is None or batch != checked_batch or batch.contour != self.contour.value:
            self._on_application_precheck_error("Блок изменился во время проверки")
            return
        expected = {codes_module.parse(code).ki for code in batch.codes}
        actual = {info.code for info in infos}
        if len(expected) != batch.total or actual != expected or len(infos) != batch.total:
            self._on_application_precheck_error("ЧЗ не вернул сведения обо всех КИН")
            return
        if any(not info.found or not info.valid or info.gtin != batch.gtin
               or info.package_type not in ("SET", "PRODUCT_SET", "LEVEL1")
               or not same_group(info.product_group, batch.product_group)
               for info in infos):
            self._on_application_precheck_error(
                "Не все коды подтверждены как КИН наборов этой товарной группы")
            return
        states = {info.state for info in infos}
        if states == {CodeState.APPLIED}:
            batch.cis_type = "SET"
            issue_module.mark_application(batch, "APPLIED_EXTERNAL", report_id="")
            self._set_busy(False)
            self.reload_batches(select=batch_id)
            self.notify("Все КИН уже нанесены. Отчёт повторно не отправлен.",
                        ToastKind.SUCCESS)
            return
        if states != {CodeState.EMITTED}:
            self._on_application_precheck_error(
                "КИН имеют разные или неподходящие статусы. Отчёт не отправлен.")
            return
        batch.cis_type = "SET"
        try:
            application_module.payload(batch)
            issue_module.mark_application(batch, "SENDING", report_id="")
        except (ValueError, OSError) as error:
            self._on_application_precheck_error(str(error))
            return
        self.batches_hint.setText("Подписываем и отправляем отчёт о нанесении в СУЗ…")
        run_task(
            service.send_set_application, batch, self.suz_credentials,
            self.contour, self.thumbprint, self.settings.marking_inn,
            on_result=lambda result: self._on_application_sent(batch_id, result),
            on_error=lambda message: self._on_application_send_error(batch_id, message),
        )

    def _on_application_sent(self, batch_id: str, result: tuple) -> None:
        report_id, credentials = result
        self._adopt_credentials(credentials)
        batch = issue_module.load(batch_id)
        if batch is not None:
            issue_module.mark_application(batch, "PENDING", report_id)
        self._set_busy(False)
        self.reload_batches(select=batch_id)
        self.notify("Отчёт принят СУЗ. Проверяем результат обработки…", ToastKind.INFO)
        self._application_poll_attempts[batch_id] = 12
        self.check_set_application_status(batch_id)

    def _on_application_send_error(self, batch_id: str, message: str) -> None:
        batch = issue_module.load(batch_id)
        if batch is not None:
            issue_module.mark_application(batch, "UNKNOWN", error=message)
        self._set_busy(False)
        self.reload_batches(select=batch_id)
        self.batches_hint.setText("Результат отправки неизвестен. Проверьте отчёты в СУЗ.")
        self.notify("Результат отправки неизвестен: проверьте отчёты в СУЗ. "
                    "Автоматический повтор заблокирован.", ToastKind.WARNING)

    def check_set_application_status(self, batch_id: str = "") -> None:
        if self._busy:
            return
        chosen = self._selected_batch()
        batch = issue_module.load(batch_id or chosen.id) if batch_id or chosen else None
        if batch is None:
            self.notify("Выберите блок КИН набора", ToastKind.WARNING)
            return
        if batch.contour != self.contour.value:
            self.notify("Выберите контур, в котором отправлен отчёт", ToastKind.WARNING)
            return
        report_id = batch.application_report_id
        if not report_id:
            if batch.application_status not in ("SENDING", "UNKNOWN"):
                self.notify("У выбранного блока нет номера отчёта о нанесении", ToastKind.WARNING)
                return
            entered, accepted = QInputDialog.getText(
                self, "Номер отчёта о нанесении",
                "Найдите отчёт в СУЗ и введите его идентификатор для проверки:")
            if not accepted:
                return
            try:
                report_id = str(UUID(entered.strip()))
            except ValueError:
                self.notify("Номер отчёта должен быть UUID из СУЗ", ToastKind.WARNING)
                return
        self._set_busy(True)
        self.batches_hint.setText("Читаем статус отчёта о нанесении в СУЗ…")
        run_task(
            service.set_application_status, report_id,
            self.suz_credentials, self.contour, self.thumbprint,
            self.settings.marking_inn,
            on_result=lambda result: self._on_application_status(batch, report_id, result),
            on_error=self._on_application_status_error,
        )

    def _on_application_status(self, checked_batch: issue_module.Batch,
                               report_id: str, result: tuple) -> None:
        (status, reason), credentials = result
        batch_id = checked_batch.id
        batch = issue_module.load(batch_id)
        if batch is None or batch != checked_batch or batch.contour != self.contour.value:
            self._on_application_status_error("Блок изменился во время проверки")
            return
        self._adopt_credentials(credentials)
        issue_module.mark_application(batch, status, report_id, error=reason)
        self._set_busy(False)
        self.reload_batches(select=batch_id)
        if status == application_module.DONE:
            self._application_poll_attempts.pop(batch_id, None)
            self.notify("Отчёт обработан успешно. КИН готовы к формированию набора.",
                        ToastKind.SUCCESS)
        elif status in application_module.FAILED:
            self._application_poll_attempts.pop(batch_id, None)
            title = application_module.STATUS_TITLES[status]
            details = f" {reason}" if reason else ""
            if status in application_module.RETRYABLE:
                details += " После устранения причины нажмите «Повторить нанесение…»."
            self.notify(f"Отчёт о нанесении: {title}.{details}",
                        ToastKind.ERROR)
        else:
            self.notify(f"Отчёт о нанесении: {status}. Проверка продолжится автоматически.",
                        ToastKind.INFO)
            remaining = self._application_poll_attempts.get(batch_id, 0)
            if remaining:
                self._application_poll_attempts[batch_id] = remaining - 1
                QTimer.singleShot(15_000, lambda: self._poll_application_later(batch_id))

    def _poll_application_later(self, batch_id: str) -> None:
        batch = issue_module.load(batch_id)
        if (not self._busy and batch_id in self._application_poll_attempts
                and batch and batch.application_status in application_module.PENDING):
            self.check_set_application_status(batch_id)

    def _on_application_status_error(self, message: str) -> None:
        self._set_busy(False)
        self.batches_hint.setText(f"Статус отчёта пока не получен: {message}")
        self.notify("Статус не получен. Отчёт повторно не отправлен.", ToastKind.WARNING)

    def send_batches_to_sets(self) -> None:
        """Передаёт сохранённые коды СУЗ в черновик формирования наборов."""
        rows = sorted({index.row() for index in self.batches.selectionModel().selectedRows()})
        if not rows:
            self.notify("Выберите блоки с кодами наборов", ToastKind.WARNING)
            return
        if (self.sets_tab.set_code or self.sets_tab.codes
                or self.sets_tab._pending_submission()):
            self.notify(
                "Во вкладке «Формирование наборов» уже есть черновик. "
                "Завершите или очистите его перед переносом КИН.", ToastKind.WARNING)
            return

        batches = [issue_module.load(self._batches[row].id) for row in rows]
        if any(batch is None for batch in batches):
            self.notify("Один из блоков не найден на диске. Обновите список блоков.",
                        ToastKind.ERROR)
            return
        if any(batch.contour != self.contour.value for batch in batches):
            self.notify("Выберите блоки текущего контура СУЗ", ToastKind.WARNING)
            return
        codes = [code for batch in batches for code in batch.codes]
        parsed = [codes_module.parse(code) for code in codes]
        if (not codes or any(not item.valid or not item.ki for item in parsed)
                or len({item.ki for item in parsed}) != len(parsed)
                or len({item.gtin for item in parsed}) != 1):
            self.notify(
                "Блоки должны содержать уникальные корректные КИН одного GTIN.",
                ToastKind.WARNING)
            return
        loaded = self.sets_tab.load_set_codes("\n".join(codes))
        if loaded != len(codes):
            self.notify("Не все КИН перенесены. Проверьте черновик набора.",
                        ToastKind.ERROR)
            return
        self.tabs.setCurrentIndex(SETS_TAB)
        self.notify(f"Передано КИН наборов: {loaded}. Добавьте коды вложений.",
                    ToastKind.SUCCESS)

    def print_batch(self) -> None:
        rows = sorted({index.row() for index in self.batches.selectionModel().selectedRows()})
        if len(rows) > 1:
            selected = [self._batches[row] for row in rows]
            try:
                dialog = PrintQueueDialog(selected, self)
            except ValueError as error:
                self.notify(str(error), ToastKind.WARNING)
                return
            dialog.exec()
            self.reload_batches()
            return
        batch = self._selected_batch()
        if batch is None:
            self.notify("Выберите блок кодов в списке", ToastKind.WARNING)
            return
        PrintDialog(batch, self).exec()
        self.reload_batches(select=batch.id)

    def delete_batch(self) -> None:
        """Убирает блок из списка: файл с кодами уезжает в подпапку, а не стирается."""
        batch = self._selected_batch()
        if batch is None:
            self.notify("Выберите блок кодов в списке", ToastKind.WARNING)
            return
        lines = [f"{batch.name or batch.gtin} · {batch.total} кодов, напечатано "
                 f"{batch.printed_count}."]
        if batch.printed_count < batch.total:
            lines.append(f"\nНе напечатано ещё {batch.left} этикеток.")
        if not batch.introduced and not batch.doc_id:
            lines.append("\nВ оборот этот блок не вводился.")
        lines.append("\nКоды оплачены, а повторно СУЗ их не выдаёт. Файл не "
                     "стирается: он переедет в подпапку «deleted» рядом с "
                     "остальными блоками.")
        confirm = QMessageBox(self)
        confirm.setWindowTitle("Удалить блок кодов")
        confirm.setIcon(QMessageBox.Icon.Warning)
        confirm.setText("Убрать блок из списка?")
        confirm.setInformativeText("\n".join(lines))
        yes = confirm.addButton("Удалить", QMessageBox.ButtonRole.DestructiveRole)
        cancel = confirm.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        confirm.setDefaultButton(cancel)
        confirm.exec()
        if confirm.clickedButton() is not yes:
            return
        try:
            issue_module.delete(batch)
        except OSError as error:
            self.notify(f"Не удалось удалить блок: {error}", ToastKind.ERROR)
            return
        self.reload_batches()
        self.notify("Блок убран из списка. Файл — в подпапке «deleted»",
                    ToastKind.SUCCESS)

    def _send_problem(self, batch: issue_module.Batch) -> dict[str, str]:
        """Почему этот блок нельзя отправить из программы, по видам документа.

        Пустая строка — можно. Условия общие (контур, сертификат, вход), а вот
        поддержка товарной группы у остатков своя: тип документа проверен только
        для лёгкой промышленности.
        """
        common = ""
        if batch.contour and batch.contour != self.contour.value:
            common = (f"блок получен в контуре «{_contour_title(batch.contour)}», а "
                      f"выбран «{self.contour.title}».")
        elif not self.thumbprint:
            common = "не выбран сертификат, а документ подписывается."
        elif not service.signed_in():
            common = ("не выполнен вход по сертификату — документ уходит от имени "
                      "организации. Войдите на вкладке «Проверка кодов».")
        elif service.current().contour != self.contour:
            common = "вход выполнен в другом контуре — войдите заново."
        problems = {"remark": common, "ostatky": common}
        if not common:
            try:
                introduce_module.document_type(batch.product_group)
            except introduce_module.IntroduceProblem as error:
                problems["ostatky"] = str(error)
        return problems

    def introduce_batch(self) -> None:
        """Ввод в оборот: отправка документа из программы или сохранение файла."""
        batch = self._selected_batch()
        if batch is None:
            self.notify("Выберите блок кодов в списке", ToastKind.WARNING)
            return
        self._introduce(batch)

    def _introduce(self, batch: issue_module.Batch, previous: Sequence[str] = (),
                   fixed_range: tuple[int, int] | None = None) -> None:
        # Документ отправляется от имени организации, под которой выполнен вход:
        # её ИНН и подставляется. Набирать его руками значит ошибиться в цифре.
        inn = (service.current().inn if service.signed_in() else "") \
            or self.settings.marking_inn
        dialog = IntroduceDialog(batch, inn, self.contour, self._send_problem(batch),
                                 self, previous=previous, fixed_range=fixed_range)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        if not accepted:
            self.reload_batches(select=batch.id)
            return
        if dialog.action == "file":
            self.reload_batches(select=batch.id)
            self.notify(f"Файл ввода в оборот сохранён: {dialog.saved_path}. "
                        "Загрузите его в личном кабинете системы маркировки.",
                        ToastKind.SUCCESS)
            return
        if dialog.action == "send":
            self._send_document(batch, dialog.document, dialog.covered)

    def _send_document(self, batch: issue_module.Batch,
                       document: "introduce_module.Document", covered: int) -> None:
        """Отправляет документ и ждёт итога. Номер сохраняется сразу после создания."""
        self._set_busy(True)
        self.batches_hint.setStyleSheet("")
        self.batches_hint.setText(
            "Подписываем и отправляем документ — КриптоПро может спросить пароль…")

        def created(doc_id: str) -> None:
            # Номер документа — единственное, по чему потом узнают его судьбу.
            issue_module.mark_sent(batch, doc_id, covered)

        run_task(
            introduce_module.send,
            document, self.thumbprint, batch.product_group, self.contour,
            on_created=created,
            on_result=lambda sent: self._on_document_sent(batch, sent),
            on_error=lambda message: self._on_document_error(batch, message),
        )

    def _on_document_sent(self, batch: issue_module.Batch,
                          sent: "introduce_module.Sent") -> None:
        self._set_busy(False)
        # Файл на диске мог обновиться в фоне — берём его, а не устаревший объект.
        fresh = issue_module.load(batch.id) or batch
        if sent.status.code:
            issue_module.mark_status(fresh, sent.status.code, sent.status.failed)
        self.reload_batches(select=batch.id)
        self._report_document(sent.doc_id, sent.status)

    def _report_document(self, doc_id: str, status: "introduce_module.DocStatus") -> None:
        if status.done:
            self.batches_hint.setStyleSheet("")
            self.batches_hint.setText(f"Документ {doc_id}: {status.title}.")
            self.notify(f"Ввод в оборот выполнен: {status.title}. Документ {doc_id}",
                        ToastKind.SUCCESS)
        elif status.failed:
            self.batches_hint.setStyleSheet(f"color: {Palette.DANGER};")
            self.batches_hint.setText(f"Документ {doc_id}: {status.text}")
            self.notify(f"Ввод в оборот не выполнен. Документ {doc_id}: {status.text}",
                        ToastKind.ERROR)
        elif status.errors and not status.code:
            # Статус не получен — это не отказ: документ создан, и чем он
            # закончился, неизвестно. Объявить его невыполненным значило бы
            # подтолкнуть к повторной отправке.
            reason = "; ".join(status.errors)
            self.batches_hint.setStyleSheet(f"color: {Palette.WARNING};")
            self.batches_hint.setText(
                f"Документ {doc_id} создан, но узнать его статус не удалось ({reason}). "
                "Не отправляйте повторно: посмотрите статус кнопкой «Статус документа» "
                "или в личном кабинете.")
            self.notify(f"Документ {doc_id} создан, но его статус не получен: {reason}. "
                        "Повторно не отправляйте.", ToastKind.WARNING)
        else:
            self.batches_hint.setStyleSheet(f"color: {Palette.WARNING};")
            self.batches_hint.setText(
                f"Документ {doc_id} создан, итога пока нет: {status.text}. "
                "Нажмите «Статус документа» через минуту-другую.")
            self.notify(f"Документ {doc_id} создан, итога пока нет ({status.title}). "
                        "Проверьте статус позже.", ToastKind.WARNING)

    def _on_document_error(self, batch: issue_module.Batch, message: str) -> None:
        self._set_busy(False)
        self.reload_batches(select=batch.id)
        self.batches_hint.setStyleSheet(f"color: {Palette.DANGER};")
        self.batches_hint.setText(f"Документ не отправлен: {message}")
        self.notify(f"Документ не отправлен: {message}", ToastKind.ERROR)

    def refresh_document_status(self) -> None:
        """Спрашивает, чем закончилась проверка отправленного документа."""
        batch = self._selected_batch()
        if batch is None or not batch.doc_id:
            self.notify("У выбранного блока нет отправленного документа",
                        ToastKind.WARNING)
            return
        if not service.signed_in():
            self.notify("Войдите по сертификату на вкладке «Проверка кодов»",
                        ToastKind.WARNING)
            return
        if (batch.contour and batch.contour != self.contour.value) \
                or service.current().contour is not self.contour:
            self.notify("Выберите контур отправленного документа и войдите в него заново",
                        ToastKind.WARNING)
            return
        self._set_busy(True)
        run_task(
            introduce_module.status, batch.doc_id, batch.product_group, self.contour,
            on_result=lambda status: self._on_status(batch, status),
            on_error=lambda message: self._on_document_error(batch, message),
        )

    def _on_status(self, batch: issue_module.Batch,
                   status: "introduce_module.DocStatus") -> None:
        self._set_busy(False)
        fresh = issue_module.load(batch.id) or batch
        if status.code:
            issue_module.mark_status(fresh, status.code, status.failed)
        self.reload_batches(select=batch.id)
        self._report_document(batch.doc_id, status)

    def open_batches_folder(self) -> None:
        folder = issue_module.folder()
        os.makedirs(folder, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def _show_suz(self, credentials: Credentials) -> None:
        """Возвращает в поля то, что действительно сохранено."""
        self.oms_edit.setText(credentials.oms_id)
        self.connection_edit.setText(credentials.connection_id)
        self.token_edit.setText(credentials.token)
        self.suz_host_edit.setText(credentials.host)
        self._sync_suz_hint()

    def _sync_suz_hint(self) -> None:
        if self._busy:
            return
        self.suz_hint.setStyleSheet("")
        self.suz_hint.setText(self._suz_summary())

    def _suz_summary(self) -> str:
        current = self.suz_credentials.stripped()
        if self._suz_answer:
            tail = ("" if service.ORDERING_READY else
                    " Заказ кодов пока не подключён — соединение настроено заранее.")
            return f"{self._suz_answer}.{tail}"
        if not any((current.oms_id, current.connection_id, current.token)):
            return ("ОМС ID берётся из личного кабинета СУЗ, а токен переносить "
                    "из другой программы не нужно: кнопка «Получить токен» возьмёт "
                    "его у самой СУЗ по сертификату. Реквизиты нужны только для "
                    "заказа кодов — проверка кодов и вход в ГИС МТ от них не зависят.")
        if gaps := current.missing:
            return (f"Не хватает: {', '.join(gaps)}. ОМС ID — из личного кабинета "
                    "СУЗ, токен — кнопкой «Получить токен» по сертификату.")
        return (f"Реквизиты заполнены · токен {current.masked_token} · "
                f"{_life(current)}. Реквизиты свои у каждого контура, и "
                "переключение контура показывает другой набор.")

    # --- коды --------------------------------------------------------------------

    def _reparse(self) -> None:
        """Разбирает то, что набрано в поле. Ни сети, ни входа для этого не нужно."""
        lines = codes_module.split_lines(self.codes_edit.toPlainText())
        self._batch = codes_module.parse_many(lines)
        self.tile_codes.set_value(len(self._batch.codes))
        self.tile_items.set_value(len(self._batch.by_gtin))
        self.tile_broken.set_value(len(self._batch.broken))
        self.tile_repeats.set_value(len(self._batch.duplicates))
        self.codes_hint.setText(self._codes_summary())
        trouble = bool(self._batch.broken or self._batch.duplicates)
        self.codes_hint.setStyleSheet(
            f"color: {Palette.WARNING};" if trouble else "")
        self._sync_state()

    def _codes_summary(self) -> str:
        if not self._batch.codes:
            return "Пока ни одного кода."
        parts = [self._batch.summary]
        if broken := self._batch.broken:
            first = broken[0]
            reason = first.problems[0] if first.problems else "код не разобран"
            parts.append(f"например: «{first.raw[:40]}» — {reason}")
            parts.append("испорченные коды в запрос не уходят")
        if self._batch.duplicates:
            parts.append("повтор — это либо пересчёт, либо копия кода")
        return " · ".join(parts)

    def load_file(self) -> None:
        if not self.load_codes_button.isEnabled():
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Список кодов", "",
            f"Коды маркировки (*.txt *.csv *.pdf {image_codes.FILE_PATTERNS});;"
            f"Фото ({image_codes.FILE_PATTERNS});;Все файлы (*.*)")
        if not paths:
            return
        self.load_codes_button.setEnabled(False)
        self._sync_state()
        self.codes_import_report.show()
        self._show_import_progress(0, len(paths))
        run_task(code_import.read_files, paths, on_result=self._codes_loaded,
                 on_error=self._codes_import_failed, on_progress=self._show_import_progress)

    def _show_import_progress(self, done: int, total: int) -> None:
        self.codes_import_report.setPlainText(f"Чтение файлов · {done} из {total}")

    def _append_codes(self, text: str) -> None:
        existing = self.codes_edit.toPlainText()
        self.codes_edit.setPlainText(f"{existing}\n{text}" if existing.strip() else text)
        self._parse_timer.stop()
        self._reparse()

    def _codes_loaded(self, files: list[code_import.ImportedFile]) -> None:
        self.load_codes_button.setEnabled(True)
        imported = [code for file in files for code in file.batch.codes]
        if imported:
            self._append_codes("\n".join(code.raw for code in imported))
        else:
            self._sync_state()

        valid = [code for code in imported if code.valid]
        missing = sum(file.pdf.missing_crypto for file in files if file.pdf is not None)
        repeated = len(valid) - len({code.identity for code in valid})
        failed = sum(bool(file.error) for file in files)
        lines = [
            f"Файлов: {len(files)} · Считано кодов: {len(valid)} · "
            f"Не разобрано: {len(imported) - len(valid) + missing} · Повторов: {repeated}",
            f"С криптохвостом: {sum(bool(code.full) for code in valid)} · "
            f"Файлов с ошибкой чтения: {failed}",
            "",
        ]
        for file in files:
            if file.error:
                lines.append(f"{file.name} — ошибка чтения: {file.error}")
                continue
            counts = f"считано {len(file.batch.valid)}, не разобрано {len(file.batch.broken)}"
            if file.pdf is not None:
                counts = f"считано полных марок {len(file.batch.valid)}"
                if file.pdf.missing_crypto:
                    counts += f", криптохвост не считан по подписям: {file.pdf.missing_crypto}"
                if file.pdf.pages_without_marks:
                    counts += f", страниц без считанных Data Matrix: {file.pdf.pages_without_marks}"
            lines.append(f"{file.name} — {counts}")
        self.codes_import_report.setPlainText("\n".join(lines))

    def _codes_import_failed(self, message: str) -> None:
        self.load_codes_button.setEnabled(True)
        self._sync_state()
        self.codes_import_report.setPlainText(f"Не удалось импортировать файлы: {message}")

    def save_codes(self) -> None:
        """Сохраняет разобранные коды из поля ввода, включая ещё не проверенные."""
        if self._parse_timer.isActive():
            self._parse_timer.stop()
            self._reparse()
        raw_codes = [code.raw for code in self._batch.valid]
        if not raw_codes:
            self.notify("Нет разобранных кодов для сохранения", ToastKind.WARNING)
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить список кодов", "Коды маркировки.csv", "CSV (*.csv)")
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"
        run_task(
            codes_module.save_codes_csv, path, raw_codes,
            on_result=lambda saved: self.notify(
                f"Коды сохранены: {os.path.basename(saved)}", ToastKind.SUCCESS),
            on_error=lambda message: self.notify(
                f"Не удалось сохранить коды: {message}", ToastKind.ERROR),
        )

    def clear_codes(self) -> None:
        self.codes_edit.clear()
        self.codes_import_report.hide()
        self._result = []
        self._batch = codes_module.Batch()
        self._reparse()
        self._fill_result()
        self.result_hint.setText("Список кодов очищен.")

    # --- проверка -----------------------------------------------------------------

    def run_check(self) -> None:
        if self._busy or not self.load_codes_button.isEnabled():
            return
        if not service.signed_in():
            self.notify("Сначала войдите по сертификату", ToastKind.WARNING)
            return
        wanted = [code.raw for code in self._batch.valid]
        if not wanted:
            self.notify("Нет ни одного разобранного кода", ToastKind.WARNING)
            return
        self._set_busy(True)
        self.result_hint.setText("Спрашиваем «Честный ЗНАК»…")
        run_task(
            _check,
            wanted, self.contour, not self.fresh_box.isChecked(),
            on_result=self._show_result,
            on_error=self._on_check_error,
            on_progress=lambda done, total: self.result_hint.setText(
                f"Спрашиваем «Честный ЗНАК»… {done} из {total}"),
        )

    def _on_check_error(self, message: str) -> None:
        self._set_busy(False)
        self.result_hint.setText("Проверка не выполнена.")
        self.notify(f"Не удалось проверить коды: {message}", ToastKind.ERROR)

    def _show_result(self, found: list[CodeInfo]) -> None:
        self._result = list(found)
        self._result_contour = self.contour
        self._set_busy(False)
        self.tile_circulation.set_value(sum(1 for i in found if i.state.sellable))
        self.tile_elsewhere.set_value(
            sum(1 for i in found if i.found and not i.state.sellable))
        self.tile_alien.set_value(sum(1 for i in found if i.owner_inn and not i.ours))
        self.tile_missing.set_value(sum(1 for i in found if not i.found))
        self.tile_permits.set_value(sum(1 for i in found if i.permit_state.troubled))
        self._fill_result()
        self.reload_journal()

    def _troubled(self, item: CodeInfo) -> bool:
        """Код, на котором стоит остановиться: чужой, не в обороте, неизвестный
        или требует проверки разрешительных документов."""
        return (bool(item.problems) or not item.found or not item.state.sellable
                or (bool(item.owner_inn) and not item.ours)
                or item.permit_state.troubled
                or item.permit_state is PermitState.SET_CONTENTS)

    def _toggle_result(self) -> None:
        self._toggle_table(self.result, self.result_expand)

    def _toggle_progress(self) -> None:
        self._toggle_table(self.progress, self.progress_expand)

    @staticmethod
    def _toggle_table(table: QTableWidget, button: QPushButton) -> None:
        """Растягивает таблицу по высоте или возвращает её прежний размер."""
        expanded = table.minimumHeight() == 0
        table.setMinimumHeight(RESULT_EXPANDED_HEIGHT if expanded else 0)
        button.setText("Свернуть" if expanded else "Развернуть")
        button.setIcon(icons.icon("collapse" if expanded else "expand"))
        table.updateGeometry()

    def _on_result_activated(self, row: int, _column: int) -> None:
        if not 0 <= row < len(self._shown):
            return
        info = self._shown[row]
        full = self._full_code(info)
        dialog = CodeInfoDialog(info, self, print_blocked="" if full else (
            "Нет криптохвоста: в таблице только код идентификации, а этикетка без "
            "ключа проверки — «сомнительный товар». Отсканируйте код с товара в "
            "поле кодов и проверьте заново — тогда его можно напечатать"))
        dialog.exec()
        if not dialog.action:
            return
        if dialog.action == CodeInfoDialog.PRINT:
            self._print_code(info, full)
        elif dialog.action == CodeInfoDialog.REMARK:
            self._remark_code(info)
        elif dialog.action == CodeInfoDialog.WITHDRAW:
            self._withdraw_code(info)
        elif dialog.action == CodeInfoDialog.TECHNICAL_CARD:
            self._technical_card(info)
        elif dialog.action == CodeInfoDialog.PACKAGE:
            self._show_code_package(info.code)
        elif dialog.action == CodeInfoDialog.RETURN:
            self._prepare_return((info.code,))

    def _return_checked_codes(self) -> None:
        self._prepare_return(tuple(info.code for info in self._result))

    def _prepare_return(self, codes: tuple[str, ...]) -> None:
        if self._busy:
            return
        current = service.current()
        if (not service.signed_in() or not current.inn or not current.thumbprint
                or current.contour is not self.contour or self._result_contour is not self.contour):
            self.notify("Войдите по сертификату и проверьте коды в выбранном контуре.",
                        ToastKind.WARNING)
            return
        self._set_busy(True)
        self.result_hint.setText("Уточняем статусы кодов для возврата…")
        thumbprint, contour = current.thumbprint, current.contour
        run_task(
            return_to_circulation.prepare, codes, current.inn, thumbprint, contour,
            on_result=lambda result: self._confirm_return(result, thumbprint, contour),
            on_error=self._return_failed,
        )

    def _confirm_return(self, result: tuple[list[return_to_circulation.Document], int],
                        thumbprint: str, contour: Contour) -> None:
        documents, circulating = result
        if not documents:
            self._set_busy(False)
            self.result_hint.setText("По текущим статусам нет кодов для возврата.")
            return
        count = sum(len(document.codes) for document in documents)
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Возврат в оборот")
        dialog.setText(f"Подписать и отправить документы на возврат {count} кодов?")
        details = (f"Причина возврата — {return_to_circulation.REASON_TITLE} "
                   f"({return_to_circulation.REASON}).\n")
        details += (f"Документов: {len(documents)}. ИНН: {documents[0].inn}. "
                    f"Контур: {contour.title}.")
        if circulating:
            details += f" Уже в обороте и исключено из возврата: {circulating}."
        dialog.setInformativeText(details)
        dialog.setDetailedText("\n\n".join(
            "\n".join((document.group, *document.codes)) for document in documents))
        send = dialog.addButton("Подписать и отправить", QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is not send:
            self._set_busy(False)
            self._fill_result()
            return
        self.result_hint.setText("Проверяем статусы, подписываем и отправляем возврат…")
        run_task(return_to_circulation.send, documents, thumbprint, contour,
                 on_result=self._return_finished, on_error=self._return_failed)

    def _return_finished(self, result: tuple[list[Operation], int]) -> None:
        operations, skipped = result
        self._set_busy(False)
        self.reload_journal()
        done = sum(operation.size for operation in operations
                   if operation.status is OperationStatus.DONE)
        message = f"Возвращено в оборот кодов: {done}."
        if skipped:
            message += f" Уже в обороте и исключено из возврата: {skipped}."
        for operation in operations:
            if operation.status is not OperationStatus.DONE:
                document = operation.document_id or operation.product_group
                message += f" {document}: {operation.status.title}."
        if any(operation.status is not OperationStatus.DONE for operation in operations):
            message += " Подробности в журнале операций."
        self.result_hint.setText(message)

    def _return_failed(self, message: str) -> None:
        self._set_busy(False)
        self.reload_journal()
        self.result_hint.setText("Возврат в оборот прерван. Проверьте журнал операций.")
        self.notify(message, ToastKind.ERROR)

    def _checked_set_codes(self) -> tuple[str, ...]:
        rows = sorted(index.row() for index in self.result.selectionModel().selectedRows())
        selected = (self._shown[row] for row in rows if 0 <= row < len(self._shown))
        return tuple(dict.fromkeys(item.code for item in selected
                                  if item.code and item.found and item.valid
                                  and reaggregation.is_set(item)))

    def _disband_checked_sets(self) -> None:
        if self._busy or not self.result_disband.isEnabled():
            return
        codes = self._checked_set_codes()
        if not codes:
            return
        current = service.current()
        inn, thumbprint, contour = current.inn, current.thumbprint, current.contour
        self._set_busy(True)
        self.result_hint.setText("Уточняем состав и статусы наборов в ЧЗ…")
        run_task(
            reaggregation.prepare_disband_many, codes, inn, thumbprint, contour,
            on_result=lambda result: self._confirm_disband_sets(result, inn, thumbprint, contour),
            on_error=self._disband_sets_failed,
        )

    def _confirm_disband_sets(self, result: tuple[list[CodeInfo], dict[str, str]],
                              inn: str, thumbprint: str, contour: Contour) -> None:
        ready, skipped = result
        if not ready:
            self._disband_sets_finished(([], {}), skipped)
            return
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Расформирование наборов")
        dialog.setText(f"Освободить все вложения в наборах ({len(ready)})?")
        note = f"ИНН {inn} · {contour.title} · Документов: {len(ready)}."
        note += " Для отправки требуется одобрение администратора в RetailCore."
        if skipped:
            note += f" Пропущено наборов: {len(skipped)}."
        dialog.setInformativeText(note)
        details = [f"{info.code} · {info.product_name or 'Набор'} · вложений: {len(info.children)}"
                   for info in ready]
        details.extend(f"{code} · Пропущен. {reason}" for code, reason in skipped.items())
        dialog.setDetailedText("\n".join(details))
        send = dialog.addButton("Продолжить", QMessageBox.ButtonRole.AcceptRole)
        cancel = dialog.addButton("Отмена", QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(cancel)
        dialog.exec()
        if dialog.clickedButton() is not send:
            self._set_busy(False)
            self.result_hint.setText("Расформирование отменено.")
            return
        self.result_hint.setText(f"Расформирование наборов… 0 из {len(ready)}")
        run_task(
            disband_approval.send_many, ready, inn, thumbprint, contour,
            on_result=lambda result: self._disband_sets_finished(result, skipped),
            on_error=self._disband_sets_failed,
            on_progress=lambda done, total: self.result_hint.setText(
                f"Расформирование наборов… {done} из {total}"),
        )

    def _disband_sets_finished(self, result: tuple[list[Operation], dict[str, str]] | None,
                               skipped: dict[str, str]) -> None:
        self._set_busy(False)
        if result is None:
            self.result_hint.setText(disband_approval.WAITING)
            return
        operations, errors = result
        self.reload_journal()
        done = sum(operation.status is OperationStatus.DONE for operation in operations)
        pending = sum(operation.status.pending for operation in operations)
        failed = len(operations) - done - pending + len(errors)
        summary = (f"Расформировано: {done} · Ожидают результата: {pending} · "
                   f"С ошибкой: {failed} · Пропущено: {len(skipped)}")
        self.result_hint.setText(summary)
        details = []
        for operation in operations:
            fields = (operation.reason, operation.status.title, operation.document_id, operation.error)
            details.append(" · ".join(filter(None, fields)))
        details.extend(f"{code} · Ошибка. {reason}" for code, reason in errors.items())
        details.extend(f"{code} · Пропущен. {reason}" for code, reason in skipped.items())
        dialog = QMessageBox(self)
        dialog.setWindowTitle("Результат расформирования наборов")
        dialog.setText(summary)
        dialog.setDetailedText("\n".join(details))
        dialog.exec()

    def _disband_sets_failed(self, message: str) -> None:
        self._set_busy(False)
        self.reload_journal()
        self.result_hint.setText("Расформирование прервано. Проверьте журнал операций.")
        self.notify(message, ToastKind.ERROR)

    def _show_code_package(self, code: str) -> None:
        current = service.current()
        if (not service.signed_in() or current.contour is not self.contour
                or self._result_contour is not self.contour):
            self.notify("Войдите в ЧЗ и проверьте код в выбранном контуре.", ToastKind.WARNING)
            return
        dialog = PackagesDialog((code,), self.contour, current.inn, current.thumbprint, self)
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.journal_changed.connect(self.reload_journal)
        dialog.open()

    def _technical_card(self, info: CodeInfo) -> None:
        if self.marking_catalog_tab.busy or self._busy:
            self.notify("Дождитесь завершения текущего запроса.", ToastKind.INFO)
            return
        if self._result_contour is not self.contour:
            self.notify("Проверьте код заново в выбранном контуре.", ToastKind.WARNING)
            return
        if info.raw:
            self._prefill_technical_card(info)
            return
        if not service.signed_in() or service.current().contour is not self.contour:
            self.notify("Войдите по сертификату, чтобы получить сведения о товаре.",
                        ToastKind.WARNING)
            return
        self._set_busy(True)

        def received(items: list[CodeInfo]) -> None:
            self._set_busy(False)
            item = next((item for item in items if item.code == info.code and item.found), None)
            if item is not None:
                self._prefill_technical_card(item)
            else:
                self.notify("«Честный ЗНАК» не вернул сведения об этом коде.", ToastKind.WARNING)

        def failed(message: str) -> None:
            self._set_busy(False)
            self.notify(f"Не удалось получить сведения о товаре: {message}", ToastKind.ERROR)

        run_task(service.check_exact, [info.code], self.contour, on_result=received, on_error=failed)

    def _prefill_technical_card(self, info: CodeInfo) -> None:
        try:
            draft = marking_catalog.technical_card_from_code(info)
        except ValueError as error:
            self.notify(str(error), ToastKind.WARNING)
            return
        if self.marking_catalog_tab.load_technical_card(draft):
            self.tabs.setCurrentIndex(CATALOG_TAB)

    def _full_code(self, info: CodeInfo) -> str:
        """Код вместе с криптохвостом, если он на этом компьютере есть.

        В ответе проверки хвоста нет: перед запросом он отрезается, а «Честный
        ЗНАК» его не возвращает. Взять его можно только там, где код был целым:
        в поле кодов, если его сняли сканером с товара, или в блоке, полученном
        из СУЗ. В кодах из УПД хвоста не бывает вовсе.
        """
        wanted = codes_module.parse(info.code).identity
        return self._full_codes({wanted}).get(wanted, "")

    def _full_codes(self, identities: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
        """Ищет полные коды по GTIN и серийному номеру одним проходом по источникам."""
        wanted = {identity for identity in identities if all(identity)}
        found: dict[tuple[str, str], str] = {}
        if not wanted:
            return found
        for code in self._batch.codes:
            if code.identity in wanted and (full := code.full):
                found[code.identity] = full
                wanted.remove(code.identity)
                if not wanted:
                    return found
        gtins = {gtin for gtin, _ in wanted}
        for batch in self._batches:
            if batch.gtin not in gtins:
                continue
            for raw in batch.codes:
                code = codes_module.parse(raw)
                if code.identity in wanted and (full := code.full):
                    found[code.identity] = full
                    wanted.remove(code.identity)
                    if not wanted:
                        return found
        return found

    def _sync_result_print(self) -> None:
        count = len(self.result.selectionModel().selectedRows())
        self.result_print.setEnabled(bool(count) and not self._busy)
        self.result_print.setText(f"Печать этикеток ({count})…" if count else "Печать этикеток…")

    def _sync_result_disband(self) -> None:
        current = service.current()
        available = (service.signed_in() and current.inn and current.thumbprint
                     and current.contour is self.contour and self._result_contour is self.contour)
        visible = available and any(item.found and item.valid and reaggregation.is_set(item)
                                    for item in self._shown)
        count = len(self._checked_set_codes()) if visible else 0
        self.result_disband.setVisible(bool(visible))
        self.result_disband.setEnabled(bool(count) and not (self._busy or self._polling_journal))
        self.result_disband.setText(
            f"Расформировать выбранные ({count})…" if count else "Расформировать выбранные…")

    def print_selected_codes(self) -> None:
        if self._busy:
            return
        rows = sorted(index.row() for index in self.result.selectionModel().selectedRows())
        selected: dict[tuple[str, str], str] = {}
        for row in rows:
            info = self._shown[row]
            identity = codes_module.parse(info.code).identity
            selected.setdefault(identity, info.product_name or identity[0])
        if not selected:
            return
        full = self._full_codes(set(selected))
        if not full:
            self.notify(
                "У выбранных кодов нет криптохвоста. Отсканируйте полные коды с этикеток.",
                ToastKind.WARNING)
            return
        if missing := len(selected) - len(full):
            answer = QMessageBox.question(
                self, "Печать выбранных этикеток",
                f"Кодов без криптохвоста: {missing}. Открыть печать для остальных ({len(full)})?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return
        codes = [full[identity] for identity in selected if identity in full]
        names = [name for identity, name in selected.items() if identity in full]
        batch = issue_module.Batch(
            created=datetime.now().isoformat(timespec="seconds"),
            name="Выбранные коды", codes=codes)
        PrintDialog(batch, self, names=names).exec()

    def _print_code(self, info: CodeInfo, full: str) -> None:
        """Печать этикетки с этим кодом, например взамен порванной.

        Печатается только код с криптохвостом (`full`). Блок собирается в
        памяти и без `id`: на диск он не пишется, и в списке блоков кодов из
        СУЗ от одной допечатанной этикетки ничего не появится.
        """
        if not full:
            return
        batch = issue_module.Batch(
            created=datetime.now().isoformat(timespec="seconds"), gtin=info.gtin,
            name=info.product_name, codes=[full])
        PrintDialog(batch, self).exec()

    def _withdraw_code(self, info: CodeInfo) -> None:
        """Переносит код на вкладку «Вывод из оборота». Отправки отсюда нет."""
        if self.withdrawal_tab.add_code(info.code, quiet=True) == "broken":
            self.notify("Код не разобран и в список вывода не попал",
                        ToastKind.WARNING)
            return
        self.tabs.setCurrentIndex(WITHDRAWAL_TAB)
        self.withdrawal_tab.focus_scan()

    def _remark_code(self, info: CodeInfo) -> None:
        """Замена кода новым: печать нового из блока СУЗ и документ «Перемаркировка».

        Новым берётся первый ещё не напечатанный код блока с тем же GTIN: печать
        сдвигает счётчик, поэтому один код дважды не достанется. Старый код
        уходит в «Предыдущие КИ» документа.
        """
        found = [batch for batch in self._batches
                 if batch.gtin == info.gtin and batch.left]
        if not found:
            self.notify("Для замены нужны непечатанные коды этого товара. Закажите "
                        "их на вкладке «Заказ кодов».", ToastKind.WARNING)
            return
        batch = found[0]
        if len(found) > 1:
            titles = [item.title for item in found]
            chosen, accepted = QInputDialog.getItem(
                self, "Перемаркировка", "Из какого блока взять новый код:",
                titles, 0, False)
            if not accepted:
                return
            batch = found[titles.index(chosen)]
        index = batch.printed
        dialog = PrintDialog(batch, self)
        dialog.count.setValue(1)
        dialog.exec()
        self.reload_batches(select=batch.id)
        if batch.printed <= index:
            return
        self._introduce(batch, previous=(info.code,), fixed_range=(index, index + 1))

    def _fill_result(self) -> None:
        shown = [item for item in self._result
                 if (not self.problems_box.isChecked() or self._troubled(item))
                 and (not self.permits_box.isChecked()
                      or item.permit_state.troubled)]
        self._shown = shown
        self.result_export.setEnabled(bool(shown))
        # Тысячи строк с перерисовкой на каждую ячейку заметно подвешивают окно.
        # Хуже перерисовки — автоподбор ширины: в режиме ResizeToContents Qt
        # заново замеряет всю колонку на каждую ячейку, и окно зависает на
        # минуты. Поэтому на время заполнения колонки закрепляются, а по
        # содержимому подбираются один раз в конце.
        head = self.result.horizontalHeader()
        self.result.setUpdatesEnabled(False)
        for column in _RESULT_FIT_COLUMNS:
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
        self.result.clearContents()
        self.result.setRowCount(len(shown))
        for row, item in enumerate(shown):
            owner = item.owner_name or item.owner_inn or "—"
            if item.owner_inn and not item.ours:
                owner = f"{owner} · чужой"
            cells = (item.product_name or "—",
                     f"{item.gtin} · {item.serial}" if item.gtin else item.code[:40],
                     item.state.title,
                     owner,
                     item.permit_state.title,
                     "; ".join(item.remarks))
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                # Подсказка на каждой ячейке: длинное название и длинное
                # замечание в таблицу целиком не помещаются, а прочитать их
                # нужно — иначе непонятно, что именно не так с кодом.
                cell.setToolTip(text)
                if column == 2:
                    cell.setForeground(QColor(_state_color(item)))
                elif column == 4:
                    cell.setToolTip(permits_text(item))
                    if colour := permit_color(item):
                        cell.setForeground(QColor(colour))
                self.result.setItem(row, column, cell)
        for column in _RESULT_FIT_COLUMNS:
            self.result.resizeColumnToContents(column)
            head.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.result.setUpdatesEnabled(True)
        self._sync_result_print()
        self._sync_result_disband()
        if not self._result:
            self.result_hint.setText(_RESULT_INTRO)
            return
        troubled = sum(1 for item in self._result if self._troubled(item))
        text = (f"Проверено кодов: {len(self._result)} · требуют внимания: {troubled}"
                f" · двойной щелчок по строке покажет сведения о коде")
        if any(item.permit_state.troubled for item in self._result):
            text += (". Коды без действующего РД 1С не примет («Некорректный статус "
                     "РД»): РД в код вносит поставщик, который вводил товар в оборот")
        self.result_hint.setText(text)

    def export_result(self) -> None:
        """Коды из таблицы — в Excel, как они видны сейчас, с учётом отбора."""
        if not self._shown:
            self.notify("В таблице нет кодов для выгрузки", ToastKind.WARNING)
            return
        folder = os.path.dirname(self._upd.source) if self._upd else ""
        suggested = check_export.default_name(
            folder, only_permits=self.permits_box.isChecked())
        path, _ = QFileDialog.getSaveFileName(
            self, "Выгрузить коды", suggested, "Excel (*.xlsx)")
        if not path:
            return
        run_task(
            check_export.save,
            list(self._shown), path,
            on_result=lambda saved: self.notify(
                f"Коды выгружены: {os.path.basename(saved)}", ToastKind.SUCCESS),
            on_error=lambda message: self.notify(
                f"Не удалось выгрузить коды: {message}", ToastKind.ERROR),
        )

    # --- журнал --------------------------------------------------------------------

    def refresh_journal_statuses(self, *, silent: bool = False) -> None:
        if self._polling_journal:
            return
        if not service.signed_in() or service.current().contour is not self.contour:
            if not silent:
                self.notify("Войдите по сертификату в выбранный контур", ToastKind.WARNING)
            return
        self._polling_journal = True
        self._sync_state()
        run_task(
            service.refresh_pending,
            on_result=lambda items: self._on_journal_statuses(items, silent=silent),
            on_error=self._on_journal_status_error,
        )

    def _on_journal_statuses(self, items: list[Operation], *, silent: bool) -> None:
        self._polling_journal = False
        self._sync_state()
        self.reload_journal()
        if not silent:
            self.notify(f"Статусы проверены: {len(items)}. Выполнено: "
                        f"{sum(item.status is OperationStatus.DONE for item in items)}; "
                        f"отклонено: {sum(item.status is OperationStatus.REJECTED for item in items)}.",
                        ToastKind.INFO)

    def _on_journal_status_error(self, message: str) -> None:
        self._polling_journal = False
        self._sync_state()
        self.reload_journal()
        self.notify(f"Не удалось обновить статусы документов: {message}", ToastKind.ERROR)

    def reload_journal(self) -> None:
        run_task(
            service.history,
            JOURNAL_LIMIT,
            on_result=self._fill_journal,
            on_error=lambda message: self.notify(
                f"Не удалось прочитать журнал операций: {message}", ToastKind.ERROR),
        )

    def _fill_journal(self, operations: list[Operation]) -> None:
        self._journal = list(operations)
        self.journal.setRowCount(len(self._journal))
        for row, operation in enumerate(self._journal):
            when = (f"{operation.created_at:%d.%m.%Y %H:%M}"
                    if operation.created_at else "—")
            cells = (when, operation.kind.title, str(operation.size),
                     operation.contour.title, operation.error or operation.status.title)
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if column == 2:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                elif column == 4 and operation.kind is OperationKind.RETURN:
                    details = [text, operation.comment, operation.document_id]
                    cell.setToolTip("\n".join(filter(None, details)))
                self.journal.setItem(row, column, cell)
        self._sync_journal_hint()

    def _sync_journal_hint(self) -> None:
        # УПД продажи сюда не входят: их статус спрашивается на вкладке «Продажа».
        waiting = sum(1 for operation in self._journal if operation.status.pending
                      and operation.kind is not OperationKind.SHIP)
        if waiting:
            unresolved = sum(1 for operation in self._journal if operation.status.pending
                             and operation.kind is not OperationKind.SHIP
                             and not service.can_refresh(operation))
            self.journal_hint.setText(
                f"Ждут ответа ГИС МТ: {waiting}. Войдите по сертификату и нажмите "
                "«Обновить статусы» для документов выбранного контура."
                + (f" Для {unresolved} операций не хватает номера документа или "
                   "данных для опроса — проверьте их в личном кабинете."
                   if unresolved else ""))
            self.journal_hint.setStyleSheet(f"color: {Palette.WARNING};")
            return
        self.journal_hint.setStyleSheet("")
        self.journal_hint.setText(
            "Операции хранятся на этом компьютере: они подписаны личным "
            "сертификатом и через общий сервер не проходят.")

    # --- сверка с документом ----------------------------------------------------

    def _on_tab_changed(self, index: int) -> None:
        if button := self.tools.button(index):
            button.setChecked(True)
        self.subtitle.setText(TAB_SUBTITLES.get(index, ""))
        if index == RECONCILE_TAB:
            self._focus_scan()
        elif index == EXPIRY_TAB:
            self.expiry_tab.focus_scan()
        elif index == WITHDRAWAL_TAB:
            self.withdrawal_tab.prefill_inn()
            self.withdrawal_tab.focus_scan()
        elif index == SALE_TAB:
            self.sale_tab.reload_sent()
            self.sale_tab.focus_scan()
        elif index == SETS_TAB:
            self.sets_tab.prefill_inn()
            self.sets_tab.focus_scan()

    def _participant_inn(self) -> str:
        """ИНН, от имени которого уходят документы: вошедшей организации, иначе выбранной."""
        return (service.current().inn if service.signed_in() else "")             or self.settings.marking_inn

    def _focus_scan(self) -> None:
        """Курсор в поле сканирования. Без этого сканер печатает мимо."""
        if self._session is not None:
            self.scan_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def load_upd(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "УПД с кодами маркировки", "",
            "Документы ЭДО (*.xml *.zip);;Все файлы (*.*)")
        if not path:
            return
        # Разбор идёт прямо здесь, без фоновой задачи: документ на сотню строк —
        # это два десятка килобайт, и окно не успевает моргнуть. Фоновая задача
        # ради такого только развела бы обработку ошибок по двум местам.
        try:
            document = upd_module.read(path)
        except UpdProblem as problem:
            self.notify(str(problem), ToastKind.ERROR)
            return
        self._upd = document
        self._session = Reconciliation(document)
        self._clear_verdict()
        self._rematch()
        self._sync_reconcile()
        self.tabs.setCurrentIndex(RECONCILE_TAB)
        self._focus_scan()
        if repeated := self._session.repeated_in_document:
            # Это ошибка поставщика, и заметить её нужно до сверки: строку с
            # таким кодом не закрыть в принципе — второй такой вещи в коробке
            # нет, а недостача покажется нашей.
            self.notify(
                f"В документе {len(repeated)} кодов записаны дважды — "
                "сверить их до конца не выйдет, это ошибка поставщика",
                ToastKind.WARNING)
        else:
            self.notify(f"{document.title}: к сверке {self._session.total} кодов",
                        ToastKind.SUCCESS)

    def forget_upd(self) -> None:
        self._upd = None
        self._session = None
        self._matches = []
        self.scan_edit.clear()
        self._clear_verdict()
        self._sync_reconcile()

    def accept_scan(self) -> None:
        """Принимает один код из поля сканирования.

        Поле очищается всегда — и после удачного скана, и после лишнего кода.
        Оставленный в нём код сканер допишет своим, и следующая вещь окажется
        «не разобрана» по нашей вине.
        """
        text = codes_module.from_keyboard(self.scan_edit.text().strip())
        self.scan_edit.clear()
        if self._session is None:
            if text:
                self.notify("Сначала загрузите УПД, с которым сверяемся",
                            ToastKind.WARNING)
            return
        if not text:
            return
        scan = self._session.scan(text)
        self._show_verdict(scan)
        self._sync_reconcile()
        self._reveal(scan)

    def undo_scan(self) -> None:
        if self._session is None:
            return
        scan = self._session.undo()
        if scan is None:
            self.notify("Отменять нечего: ни одного скана ещё не было",
                        ToastKind.INFO)
            return
        self._clear_verdict(f"Скан снят: {scan.title}")
        self._sync_reconcile()
        self._focus_scan()

    def restart_reconcile(self) -> None:
        if self._session is None:
            return
        self._session.reset()
        self._clear_verdict("Сверка начата заново.")
        self._sync_reconcile()
        self._focus_scan()

    def _on_sound_changed(self, enabled: bool) -> None:
        self.settings.marking_reconcile_sound = enabled
        self.settings.save()

    def _show_verdict(self, scan: Scan) -> None:
        """Ответ на скан: цвет, товар и — если что-то не так — что именно."""
        color, background = VERDICT_COLORS[scan.verdict]
        where = f" · {scan.line.title}" if scan.line else ""
        note = f" — {scan.note}" if scan.note else ""
        self.verdict_label.setText(f"{scan.verdict.title}{where}{note}")
        self.verdict_label.setStyleSheet(
            f"color: {color}; background: {background}; font-size: 15px;"
            f" font-weight: 600; border-radius: {Metrics.RADIUS}px;"
            " padding: 10px 14px;")
        self.verdict_label.show()
        if not scan.verdict.good and self.sound_box.isChecked():
            QApplication.beep()

    def _clear_verdict(self, text: str = "") -> None:
        self.verdict_label.setText(text)
        self.verdict_label.setVisible(bool(text))
        self.verdict_label.setStyleSheet(
            f"color: {Palette.TEXT_MUTED}; padding: 10px 14px;" if text else "")

    def _sync_reconcile(self) -> None:
        """Приводит плитки, таблицы и кнопки сверки к тому, что уже сверено."""
        session = self._session
        document = self._upd
        self.tile_upd_lines.set_value(len(document.marked_lines) if document else 0)
        self.tile_upd_codes.set_value(document.expected if document else 0)
        self.tile_scanned.set_value(session.done if session else 0)
        self.tile_left.set_value(session.left if session else 0)
        self.tile_extra.set_value(len(session.extra) if session else 0)
        self.tile_scan_repeats.set_value(session.repeats if session else 0)

        self.upd_hint.setText(
            document.summary if document else
            "Документ не загружен. Нужен тот же XML, что пришёл по ЭДО, — он "
            "лежит в папке с документом рядом с печатной формой.")
        self.scan_edit.setEnabled(session is not None)
        self.scan_tiles.setVisible(session is not None)
        self.sound_box.setVisible(session is not None)
        self.scan_hint.setVisible(session is not None)
        for button in (self.upd_check_button, self.upd_report_button,
                       self.upd_forget_button, self.undo_button,
                       self.restart_button):
            button.setEnabled(session is not None)
        # Выгружать есть что, только когда хоть один код уже отсканирован.
        self.upd_expiry_button.setEnabled(
            session is not None and bool(session.scanned_codes))

        if session is None:
            self.scan_hint.setText("")
            self.scan_hint.setStyleSheet("")
        else:
            self.scan_hint.setText(session.summary)
            # Цветом помечается только несошедшееся: зелёный на каждой подписи
            # перестаёт что-либо значить к третьей коробке.
            trouble = bool(session.extra) or bool(session.repeats)
            self.scan_hint.setStyleSheet(
                f"color: {Palette.DANGER};" if trouble else "")
        self._fill_progress()
        self._fill_extra()
        self._sync_onec_hint()

    def _reveal(self, scan: Scan) -> None:
        """Подводит таблицу к строке, по которой только что пикнули.

        В документе на полсотни строк нужная почти всегда за пределами экрана,
        а посмотреть на неё хочется ровно после скана: сколько по ней осталось —
        это и есть «доставать ли из коробки ещё такую же».
        """
        if scan.line is None:
            return
        for row in range(self.progress.rowCount()):
            cell = self.progress.item(row, 0)
            if cell is not None and cell.data(Qt.ItemDataRole.UserRole) == scan.line.number:
                self.progress.selectRow(row)
                self.progress.scrollToItem(
                    cell, QAbstractItemView.ScrollHint.PositionAtCenter)
                return

    def _fill_progress(self) -> None:
        items = self._session.progress if self._session else []
        if self.open_only_box.isChecked():
            items = [item for item in items if not item.done]
        self.progress.setRowCount(len(items))
        for row, item in enumerate(items):
            found = self._match_of(item.line.number)
            cells = (item.line.title, item.line.gtin, str(item.expected),
                     str(item.scanned), item.state, _onec_cell(found))
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setToolTip(_onec_tip(found) if column == 5 else text)
                if column == 0:
                    # Номер строки документа держится в самой ячейке: искать её
                    # потом по названию или GTIN значило бы промахнуться на
                    # двух строках одного товара.
                    cell.setData(Qt.ItemDataRole.UserRole, item.line.number)
                if column in (2, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                          | Qt.AlignmentFlag.AlignVCenter)
                if column == 4:
                    cell.setForeground(QColor(
                        Palette.SUCCESS if item.done else Palette.WARNING))
                if column == 5 and (colour := _onec_colour(found)):
                    cell.setForeground(QColor(colour))
                self.progress.setItem(row, column, cell)
        if self._session is None:
            self.progress_hint.setText(
                "Сверка идёт без сети и без сертификата: документ и коды на "
                "товаре сравниваются на этом компьютере.")
            return
        if self._session.complete:
            self.progress_hint.setText(
                "Сошлось: всё из документа найдено, лишнего не приехало. "
                "Документ можно подписывать.")
            self.progress_hint.setStyleSheet(f"color: {Palette.SUCCESS};")
            return
        self.progress_hint.setStyleSheet("")
        # «Осталось», а не «не найдено»: посреди сверки непросканированное —
        # это ещё не недостача, а очередь. Недостачей оно станет, когда коробка
        # кончится, и решает это человек, а не программа.
        self.progress_hint.setText(
            f"Осталось просканировать: {self._session.left} · лишних кодов: "
            f"{len(self._session.extra)}. Расхождения стоит закрыть до подписания "
            "УПД: после него товар уже числится за нами.")

    def _fill_extra(self) -> None:
        found = self._session.extra if self._session else []
        self.extra.setRowCount(len(found))
        for row, scan in enumerate(found):
            cells = (f"{scan.at:%H:%M:%S}", scan.raw, scan.note)
            for column, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                cell.setToolTip(text)
                if column == 2:
                    cell.setForeground(QColor(Palette.DANGER))
                self.extra.setItem(row, column, cell)
        self.extra_card.setVisible(bool(found))

    def codes_to_check(self) -> None:
        """Переносит коды документа на вкладку проверки.

        Сверка и проверка отвечают на разные вопросы, и один без другого
        неполон: сверка говорит, что приехало ровно то, что в документе, а
        «Честный ЗНАК» — что эти коды в обороте и принадлежат поставщику.
        """
        if self._upd is None:
            return
        codes = [mark.value for _, mark in self._upd.marks]
        # Товар, переданный по количеству (ОСУ), в документе кодов не имеет:
        # спросить можно только о тех экземплярах, что уже сняты сканером.
        if self._session is not None:
            codes += [scan.raw for scan in self._session.by_count]
        if not codes:
            self.notify("В документе нет кодов экземпляров — товар передан по "
                        "количеству. Сначала отсканируйте его при сверке",
                        ToastKind.WARNING)
            return
        text = "\n".join(codes)
        existing = self.codes_edit.toPlainText().strip()
        self.codes_edit.setPlainText(f"{existing}\n{text}" if existing else text)
        self._reparse()
        self.tabs.setCurrentIndex(CHECK_TAB)
        self.notify(
            f"Перенесено кодов: {len(codes)}. "
            "Для проверки нужен вход по сертификату", ToastKind.INFO)

    def codes_to_expiry(self) -> None:
        """Переносит отсканированные при сверке коды на вкладку «Срок годности».

        Сверка отвечает, то ли приехало, а срок годности — до какого числа оно
        годно, и смотреть его по тем же вещам удобно сразу, пока они на столе:
        второй раз сканировать их незачем.
        """
        if self._session is None or not self._session.scanned_codes:
            self.notify("Сначала отсканируйте коды при сверке", ToastKind.WARNING)
            return
        # В коде маркировки срока нет, он спрашивается у «Честного ЗНАКа», а для
        # этого нужен вход. Сказать об этом лучше до переноса, чем строкой
        # ошибки напротив каждого кода.
        if not service.signed_in():
            self.notify("Срок спрашивается у «Честного ЗНАКа» — войдите по "
                        "сертификату на вкладке «Проверка кодов»", ToastKind.WARNING)
            return
        added, skipped = self.expiry_tab.add_codes(
            self._session.scanned_codes, origin=self._session.document.title)
        self.tabs.setCurrentIndex(EXPIRY_TAB)
        tail = f" (уже были в журнале: {skipped})" if skipped else ""
        self.notify(f"В журнал сроков перенесено кодов: {added}{tail}",
                    ToastKind.INFO if added else ToastKind.WARNING)

    def save_report(self) -> None:
        if self._session is None:
            return
        folder = os.path.dirname(self._upd.source) if self._upd else ""
        suggested = reconcile_module.default_name(self._session, folder)
        path, _ = QFileDialog.getSaveFileName(
            self, "Сохранить акт сверки", suggested, "Excel (*.xlsx)")
        if not path:
            return
        run_task(
            reconcile_module.save_report,
            self._session, path,
            on_result=lambda saved: self.notify(
                f"Акт сверки сохранён: {os.path.basename(saved)}",
                ToastKind.SUCCESS),
            on_error=lambda message: self.notify(
                f"Не удалось сохранить акт: {message}", ToastKind.ERROR),
        )

    # --- выгрузка в 1С ------------------------------------------------------------

    def load_catalog(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Выгрузка номенклатуры из 1С",
            self.settings.marking_onec_catalog,
            "Книги Excel (*.xlsx *.xls);;Все файлы (*.*)")
        if not path:
            return
        if not self._read_catalog(path, quiet=False):
            return
        self.settings.marking_onec_catalog = path
        self.settings.save()
        self._rematch()
        self.notify(f"Номенклатура 1С: {len(self._catalog.items)} позиций",
                    ToastKind.SUCCESS)

    def _read_catalog(self, path: str, quiet: bool = True) -> bool:
        """Читает выгрузку. Молча — только когда её никто не просил читать."""
        try:
            self._catalog = onec_module.read_catalog(path)
        except OnecProblem as problem:
            self._catalog = None
            if not quiet:
                self.notify(str(problem), ToastKind.ERROR)
            return False
        return True

    def _restore_catalog(self) -> None:
        """Перечитывает выгрузку прошлого запуска.

        Молча: файл могли переложить или удалить, и упрёк об этом при каждом
        открытии вкладки — не то, ради чего её открывают. Что выгрузки нет,
        видно по подписи под кнопкой.
        """
        path = self.settings.marking_onec_catalog
        if path and os.path.exists(path):
            self._read_catalog(path)

    def _rematch(self) -> None:
        """Заново раскладывает строки документа по номенклатуре 1С."""
        if self._upd is None or self._catalog is None:
            self._matches = []
        else:
            self._matches = onec_module.match(
                self._upd.marked_lines, self._catalog,
                self.settings.marking_onec_links)
        self._fill_progress()
        self._sync_onec_hint()

    def _match_of(self, number: str) -> LineMatch | None:
        return next((item for item in self._matches
                     if item.line.number == number), None)

    def _on_progress_activated(self, cell: QTableWidgetItem) -> None:
        number = self.progress.item(cell.row(), 0)
        if number is not None:
            self._link_line(str(number.data(Qt.ItemDataRole.UserRole) or ""))

    def link_selected(self) -> None:
        row = self.progress.currentRow()
        if row < 0:
            self.notify("Выберите строку, которой нужно назначить номенклатуру",
                        ToastKind.INFO)
            return
        cell = self.progress.item(row, 0)
        if cell is not None:
            self._link_line(str(cell.data(Qt.ItemDataRole.UserRole) or ""))

    def _link_line(self, number: str) -> None:
        """Спрашивает номенклатуру для строки и запоминает ответ по GTIN."""
        if self._catalog is None:
            self.notify("Сначала загрузите выгрузку номенклатуры из 1С",
                        ToastKind.WARNING)
            return
        found = self._match_of(number)
        if found is None:
            return
        current = found.item.key if found.item else ""
        dialog = NomenclatureDialog(found.line, self._catalog, self, current)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        key = onec_module.gtin_key(found.line.gtin)
        if not key:
            # Без кода товара привязку не к чему привязать: на следующей
            # поставке та же строка придёт как новая.
            self.notify("У строки нет кода товара — привязку не запомнить",
                        ToastKind.WARNING)
            return
        if dialog.cleared:
            self.settings.marking_onec_links.pop(key, None)
        else:
            chosen = dialog.chosen
            if chosen is None:
                return
            self.settings.marking_onec_links[key] = {
                "code": chosen.code, "feature": chosen.feature,
                "name": chosen.name}
        self.settings.save()
        self._rematch()

    def save_onec(self) -> None:
        if self._session is None or not self._matches:
            return
        folder = os.path.dirname(self._upd.source) if self._upd else ""
        suggested = onec_module.default_name(self._session, folder)
        path, _ = QFileDialog.getSaveFileName(
            self, "Файл для загрузки в 1С", suggested, "Excel (*.xlsx)")
        if not path:
            return
        try:
            report = onec_module.save(
                self._matches, self._session, path,
                self.only_scanned_box.isChecked())
        except OnecProblem as problem:
            self.notify(str(problem), ToastKind.ERROR)
            return
        except OSError as error:
            self.notify(f"Не удалось сохранить файл: {error}", ToastKind.ERROR)
            return
        self._sync_onec_hint(report)
        if report.clean:
            self.notify(f"Готово к загрузке в 1С: {report.rows} кодов",
                        ToastKind.SUCCESS)
        else:
            # Молчать об этом нельзя: загруженная половина выглядит в 1С точно
            # так же, как загруженное целиком.
            self.notify(
                f"Записано {report.rows} кодов, но {report.skipped_codes} не "
                f"попало: {len(report.skipped_lines)} позиций без номенклатуры",
                ToastKind.WARNING)

    def _sync_onec_hint(self, report: onec_module.Export | None = None) -> None:
        ready = bool(self._session and self._matches
                     and any(item.ready for item in self._matches))
        self.onec_button.setEnabled(ready)
        self.link_button.setEnabled(self._catalog is not None and bool(self._matches))
        self.only_scanned_box.setEnabled(self._session is not None)
        if self._catalog is None:
            self.onec_hint.setStyleSheet("")
            self.onec_hint.setText(
                "Выгрузка номенклатуры не загружена. Нужны название, код "
                "номенклатуры и характеристика — по ним коды и лягут на товар "
                "в 1С.")
            return
        parts = [self._catalog.summary]
        if self._upd is not None:
            parts.append(onec_module.summarize(self._matches))
        if report is not None:
            parts.append(report.summary)
        self.onec_hint.setText(" · ".join(parts))
        waiting = sum(1 for item in self._matches if not item.ready)
        self.onec_hint.setStyleSheet(
            f"color: {Palette.WARNING};" if waiting else "")

    # --- горячие клавиши ----------------------------------------------------------

    def run_current(self) -> None:
        """Что делает F5 на этой странице. Зависит от открытой подвкладки.

        На сверке проверять нечего: она идёт непрерывно, скан за сканом. Зато
        ровно там F5 нужнее всего — вернуть курсор в поле сканирования, если он
        уехал в таблицу или в переключатель. А без документа F5 предлагает его
        выбрать: это и есть первое действие на странице.
        """
        if self.tabs.currentIndex() != RECONCILE_TAB:
            self.run_check()
            return
        if self._session is None:
            self.load_upd()
            return
        self._focus_scan()

    def save_current(self) -> None:
        """Что сохраняет Ctrl+S. На сверке — акт, на остальных подвкладках нечего."""
        if self.tabs.currentIndex() == RECONCILE_TAB and self._session is not None:
            self.save_report()

    # --- состояние страницы ----------------------------------------------------------

    def restore(self) -> None:
        """Читает сертификаты, реквизиты СУЗ, заказы и журнал при открытии вкладки."""
        self.reload_certificates()
        self.reload_journal()
        self._load_suz()
        self.reload_orders()
        self._restore_catalog()
        self._rematch()
        self._sync_state()
        self.refresh_journal_statuses(silent=True)

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_state()

    def _sync_state(self) -> None:
        """Приводит кнопки и подпись входа в соответствие с тем, что происходит."""
        signed = service.signed_in()
        busy = self._busy or self._polling_journal
        self.journal_status_button.setEnabled(
            signed and not busy and service.current().contour is self.contour)
        current = service.current()
        return_count = sum(return_to_circulation.eligible(item, current.inn)
                           for item in self._result) if (
            signed and current.contour is self.contour and self._result_contour is self.contour
        ) else 0
        self.result_return.setVisible(bool(return_count))
        self.result_return.setEnabled(bool(return_count) and not busy)
        self.result_return.setText(f"Вернуть в оборот ({return_count})…")
        self.login_button.setEnabled(bool(self.thumbprint) and not busy
                                     and not signed)
        self.logout_button.setEnabled(signed and not busy)
        self.certificates_button.setEnabled(not busy)
        self.organisation_button.setEnabled(bool(self.thumbprint) and not busy)
        self.certificate_box.setEnabled(not busy and not signed)
        self.contour_box.setEnabled(not busy)
        importing_codes = not self.load_codes_button.isEnabled()
        self.check_button.setEnabled(
            signed and bool(self._batch.valid) and not self._busy and not importing_codes)
        self.save_codes_button.setEnabled(bool(self._batch.valid) and not importing_codes)
        self.clear_codes_button.setEnabled(not importing_codes)
        self._sync_result_print()
        self._sync_result_disband()
        # Проверка связи с СУЗ входа по сертификату не требует: это другая
        # система и другой способ представиться.
        self.suz_check_button.setEnabled(not self._busy)
        self.suz_save_button.setEnabled(not self._busy)
        self.suz_forget_button.setEnabled(not self._busy)
        # А вот получение токена требует ключа — без выбранного сертификата
        # подписывать нечем.
        self.suz_token_button.setEnabled(bool(self.thumbprint) and not self._busy)
        self.order_button.setEnabled(not self._busy)
        self._sync_order_buttons()
        self.batch_delete_button.setEnabled(
            self._selected_batch() is not None and not self._busy)
        self.batch_application_button.setEnabled(
            self._selected_batch() is not None and not self._busy)
        self.batch_application_status_button.setEnabled(
            bool(self._selected_batch() and
                 (self._selected_batch().application_report_id or
                  self._selected_batch().application_status in ("SENDING", "UNKNOWN")))
            and not self._busy)
        self.batch_sets_button.setEnabled(
            bool(self.batches.selectionModel().selectedRows()) and not self._busy)
        if not self._busy:
            self.session_hint.setText(self._session_summary())
        self._sync_identity()
        self._sync_deadlines()
        # Боевой контур помечается цветом всегда: в песочнице ошибка ничего не
        # стоит, а здесь — стоит, и знать об этом нужно до нажатия, а не после.
        self.session_hint.setStyleSheet(
            f"color: {Palette.DANGER};"
            if self.contour is Contour.PRODUCTION else "")

    def _toggle_deadlines(self, shown: bool) -> None:
        self.deadlines_card.setVisible(shown)
        self._sync_deadlines()

    def _sync_deadlines(self) -> None:
        """Текст памятки и подпись кнопки — по сегодняшней дате.

        Дата берётся каждый раз заново: окно живёт днями, и «через 12 дней»
        вчерашнего открытия сегодня было бы неправдой.
        """
        # На кнопке — только ближайшая дата: подпись с названием группы раздувала
        # её на пол-заголовка. Что за дата, видно в подсказке и в самой памятке.
        found = deadlines.upcoming()
        compact = "padding: 3px 10px; font-size: 12px;"
        if found:
            self.deadlines_button.setText(
                f"Сроки маркировки · {deadlines.short_date(found[0][1].day)}")
            self.deadlines_button.setToolTip(
                "Скоро меняются сроки:" + "\n" + "\n".join(
                    f"{item.day:%d.%m.%Y} — {group.title}" for group, item in found))
            self.deadlines_button.setStyleSheet(
                f"color: {Palette.WARNING}; font-weight: 600; {compact}")
        else:
            self.deadlines_button.setText("Сроки маркировки")
            self.deadlines_button.setToolTip(
                "Памятка: с какой даты по каждой товарной группе маркировка "
                "обязательна и что ещё впереди")
            self.deadlines_button.setStyleSheet(compact)
        if self.deadlines_card.isVisible() or not self.deadlines_text.toPlainText():
            self.deadlines_text.setHtml(deadlines.as_html(
                muted=Palette.TEXT_MUTED, accent=Palette.WARNING))

    def _sync_identity(self) -> None:
        """Короткий статус и контур. Реквизиты организации доступны при наведении."""
        if service.signed_in():
            current = service.current()
            contour = current.contour
            who = current.organisation or current.owner or "организация не указана"
            details = [f"Организация: {who}"]
            if current.inn:
                details.append(f"ИНН {current.inn}")
            if profile := self._active_suz_profile():
                details.append(f"СУЗ: {profile}")
            self.identity_badge.setText("Вход выполнен")
            self.identity_badge.set_colors(Palette.SUCCESS, Palette.SUCCESS_SOFT)
        else:
            contour = self.contour
            details = ["Войдите по сертификату в разделе «Проверка кодов»."]
            if self.settings.marking_inn:
                name = self.settings.marking_organisation or "организация"
                details.append(f"Выбрана организация: {name}")
                details.append(f"ИНН {self.settings.marking_inn}")
            self.identity_badge.setText("Не вошли")
            self.identity_badge.set_colors(Palette.TEXT_MUTED, Palette.SURFACE_ALT)

        details.append(contour.title)
        self.identity_badge.setToolTip("\n".join(details))
        self.contour_badge.setText(contour.title)
        if contour is Contour.PRODUCTION:
            self.contour_badge.set_colors(Palette.WARNING, Palette.WARNING_SOFT)
        else:
            self.contour_badge.set_colors(Palette.TEXT_MUTED, Palette.SURFACE_ALT)

    def _active_suz_profile(self) -> str:
        """Название профиля СУЗ, чьи реквизиты сейчас действуют, — если они есть."""
        active = service.suz_credentials(self.contour).oms_id
        if not active:
            return ""
        return next((profile.name for profile in service.suz_profiles(self.contour)
                     if profile.credentials.oms_id == active), "")

    def _session_summary(self) -> str:
        if not self._crypto_available:
            return ("КриптоПро CSP на этом компьютере не найден. Без него подписать "
                    "вход нечем: система маркировки не пускает по паролю.")
        if not self._certificates:
            return ("Личных сертификатов не найдено. Подключите носитель ключа и "
                    "нажмите «Обновить список».")
        if service.signed_in():
            current = service.current()
            who = current.organisation or current.owner
            inn = f" · ИНН {current.inn}" if current.inn else ""
            return f"Вошли: {who}{inn} · {current.contour.title}"
        # Организация показывается до входа: сертификат действует за нескольких,
        # и знать, под кем пойдёт вход, нужно до нажатия, а не после.
        chosen = ""
        if self.settings.marking_inn:
            name = self.settings.marking_organisation or "организация"
            chosen = f" Вход под: {name} · ИНН {self.settings.marking_inn}."
        if self.contour is Contour.PRODUCTION:
            return ("Боевой контур: запросы уходят в настоящую систему. Проверка "
                    "кодов ничего в ней не меняет, но входить нужно рабочим "
                    f"сертификатом.{chosen}")
        return ("Песочница: данные ненастоящие, ошибка ничего не стоит. Для "
                f"настоящих кодов переключите контур на боевой.{chosen}")


def _fit_to_current(tabs: QTabWidget) -> None:
    """Размер инструмента определяется открытой вкладкой.

    `QTabWidget` берёт размер по всем страницам сразу, и «Проверка кодов» с её
    тремя карточками тянула вниз и «Заказ кодов»: страница получалась в полтора
    раза выше окна, прокручивалась, а список заказов оказывался под нижним краем.
    Скрытым страницам вертикаль объявляется игнорируемой — раскладка стопки их
    высоту тогда не считает.
    """
    current = tabs.currentIndex()
    for index in range(tabs.count()):
        page = tabs.widget(index)
        policy = page.sizePolicy()
        size_policy = QSizePolicy.Policy.Preferred if index == current else QSizePolicy.Policy.Ignored
        policy.setHorizontalPolicy(size_policy)
        policy.setVerticalPolicy(size_policy)
        page.setSizePolicy(policy)
    tabs.updateGeometry()


def _order_release_method(order) -> str:
    attributes = order.raw.get("attributes") or {}
    return str((attributes.get("releaseMethodType") if isinstance(attributes, dict) else "")
               or order.raw.get("releaseMethodType") or "")


def _order_cis_type(order, gtin: str) -> str:
    return next((str(buffer.raw.get("cisType") or "")
                 for buffer in order.buffers if buffer.gtin == gtin), "")


def _contour_title(value: str) -> str:
    return Contour.PRODUCTION.title if value == Contour.PRODUCTION.value \
        else Contour.SANDBOX.title


def _introduced_text(batch: issue_module.Batch) -> str:
    """Что показать в колонке «Ввод в оборот»."""
    if batch.doc_id:
        code = batch.doc_status
        title = introduce_module.STATUS_TITLES.get(code.upper(), code) \
            if code else "статус неизвестен"
        return f"{title} · {batch.introduced_count} из {batch.total}"
    if batch.introduced:
        moment = issue_module.parse_stamp(batch.introduced)
        return f"файл {moment:%d.%m %H:%M}" if moment else "файл готов"
    return "—"


def _life(credentials: Credentials) -> str:
    """Сколько токену осталось жить.

    Токен СУЗ действует десять часов, и до сих пор его продление означало
    сходить в другую программу. Теперь приложение обновляет его само, но знать,
    что срок на исходе, человек должен заранее — иначе обновление случится
    посреди работы и вызовет неожиданный вопрос о пароле к контейнеру.
    """
    left = credentials.expires_in
    if left is None:
        return ("когда он получен, неизвестно — при первом же обращении будет "
                "заменён своим")
    if left.total_seconds() <= 0:
        return "срок вышел — будет обновлён по сертификату при первом обращении"
    hours, minutes = divmod(int(left.total_seconds()) // 60, 60)
    remains = f"{hours} ч {minutes:02d} мин" if hours else f"{minutes} мин"
    return f"действует ещё {remains}"


def _merge(fetched: Sequence[Organisation],
           saved: Sequence[Organisation]) -> list[Organisation]:
    """Список системы плюс то, что добавляли руками.

    Первым идёт ответ ГИС МТ: он свежий и с полными названиями. Введённое
    руками не пропадает — оно и появилось потому, что справочник был недоступен.
    """
    known = list(fetched)
    seen = {item.inn for item in known}
    known.extend(item for item in saved if item.inn not in seen)
    return known


def _load_certificates() -> tuple[bool, list]:
    """Сертификаты вместе с признаком «есть ли вообще КриптоПро».

    Оба обращения идут к COM, поэтому выполняются в фоновой задаче: первый же
    вызов из потока интерфейса подвесил бы окно на время опроса хранилища.
    """
    if not service.crypto_available():
        return False, []
    return True, service.certificates()


def _check(raw_codes: Sequence[str], contour: Contour, use_cache: bool,
           progress=None) -> list[CodeInfo]:
    """Проверка кодов вместе с записью её в журнал.

    Запись делается здесь, а не после возврата в интерфейс: журнал должен
    отвечать на вопрос «что мы спрашивали», даже если окно закрыли сразу после
    ответа.
    """
    found = service.check(raw_codes, contour=contour, use_cache=use_cache,
                          progress=progress)
    service.record_check(raw_codes, contour=contour)
    return found


def _onec_cell(found: LineMatch | None) -> str:
    """Что показать в колонке «Номенклатура 1С»."""
    if found is None:
        return "—"
    if found.ready and found.item is not None:
        return found.item.short
    if found.candidates:
        # У неподтверждённой строки показывается название, а не код: решают
        # «то же это или не то» по названию, а код номенклатуры об этом не
        # говорит человеку ничего.
        return f"похоже: {found.candidates[0].name}"
    return "не найдено"


def _onec_tip(found: LineMatch | None) -> str:
    """Подсказка на ячейке. Короткого «00-00127672 · M» для решения мало."""
    if found is None:
        return "Выгрузка номенклатуры 1С не загружена — сопоставлять не с чем"
    if found.ready and found.item is not None:
        return f"{found.item.name}\n{found.kind.title}"
    if found.candidates:
        names = "\n".join(f"• {item.name} · {item.short}"
                          for item in found.candidates[:5])
        return ("Само не применяется — подтвердите двойным щелчком.\n"
                f"Ближайшее в 1С:\n{names}")
    return ("В выгрузке нет ничего похожего. Заведите товар в 1С и перечитайте "
            "выгрузку либо привяжите вручную")


def _onec_colour(found: LineMatch | None) -> str:
    if found is None:
        return ""
    if found.ready:
        return Palette.SUCCESS if found.kind is not MatchKind.MANUAL else Palette.PRIMARY
    return Palette.WARNING if found.candidates else Palette.DANGER


def _state_color(item: CodeInfo) -> str:
    if not item.found:
        return Palette.DANGER
    if item.state.sellable:
        return Palette.SUCCESS
    return Palette.WARNING
