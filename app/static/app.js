/* GarnyDS — групповой видеочат (WebRTC Mesh, 2–5 участников). */
(() => {
  "use strict";

  // ------------------------------- Константы ------------------------------- //
  const DEFAULT_NAME = "Гость";
  const MAX_NAME_LENGTH = 24;
  const DEFAULT_PORT = 8000;
  const MAX_PEERS = 8;
  const MAX_ROOM_PASSWORD = 64;
  // E2EE чата: AES-GCM 256, ключ из пароля комнаты (PBKDF2-SHA256).
  const E2EE_PREFIX = "gds1.";
  const E2EE_SALT = "GarnyDS chat room v1";
  const E2EE_ITERATIONS = 210000;
  const E2EE_TEXT_LIMIT = 1200;
  // Шумодав всегда включён: базовый (WebAudio) или умный (RNNoise).
  const NOISE_MODES = ["basic", "smart"];
  // Звук уведомления о новом участнике: короткий тон на WebAudio, без файлов.
  const NOTIFY_SOUND_KEY = "garnyds.notifySound";
  // Звуки игровых столов: шелест карт, стук фигур, щелчки — тоже на WebAudio.
  const GAME_SOUND_KEY = "garnyds.games.sound";
  const NOISE_TITLES = {
    basic: "Базовое шумоподавление (N)",
    smart: "Умный шумодав RNNoise (N)",
  };
  const NOISE_CAPTIONS = {
    basic: "Шумодав",
    smart: "Шумодав+",
  };
  // Экономия ресурсов: включается автоматически, когда на компьютере запущена
  // игра (её определяет сервер/окно), либо вручную кнопкой. Голос остаётся,
  // выключаются камера, анимации, метраж и тяжёлые звуки.
  const PERF_STORAGE_KEY = "garnyds.perf.v1";
  const PERF_POLL_INTERVAL = 10000;
  const PERF_CHAT_LIMIT = 300;
  // Картинки чата (скриншоты и вставка из буфера): на диск ничего не пишется.
  // Сервер комнаты держит в памяти только последние CHAT_IMAGE_LIMIT картинок,
  // столько же строк-превью хранит лента — старые вытесняются.
  const CHAT_IMAGE_LIMIT = 5;
  const CHAT_IMAGE_MAX_BYTES = 6 * 1024 * 1024;
  const CHAT_IMAGE_MAX_SIDE = 2560;
  const CHAT_IMAGE_HINT = "Картинка больше 6 МБ — пришлите картинку поменьше";
  const CHAT_IMAGE_TYPES = [
    "image/png",
    "image/jpeg",
    "image/webp",
    "image/gif",
    "image/bmp",
  ];
  // Расширения картинок: по ним файл с диска (перетаскивание из проводника в
  // окне программы, скрепка) узнаётся картинкой, даже если MIME-типа нет.
  const CHAT_IMAGE_EXT = {
    png: "image/png",
    jpg: "image/jpeg",
    jpeg: "image/jpeg",
    jpe: "image/jpeg",
    jfif: "image/jpeg",
    gif: "image/gif",
    webp: "image/webp",
    bmp: "image/bmp",
  };
  const PERF_VIDEO_BITRATE = 150000;
  const PERF_VIDEO_FPS = 5;
  const PERF_VIDEO_SCALE = 4;
  const RTC_CONFIG = {
    // Заполняется applyIceServers(): встроенный STUN хоста первым, затем
    // пользовательский список и расширенный базовый пул серверов.
    iceServers: [],
    bundlePolicy: "max-bundle",
    iceCandidatePoolSize: 4,
  };
  // Базовый пул STUN (первые две строки — исторические российские серверы).
  const DEFAULT_STUN_SERVERS = [
    "stun:stun.sipnet.ru:3478",
    "stun:stun.yandex.ru:3478",
    "stun:stun.sipnet.net:3478",
    "stun:stun.zadarma.com:3478",
    "stun:stun.mangotele.com:3478",
    "stun:stun.arbuz.ru:3478",
    "stun:stun.comtube.ru:3478",
    "stun:stun.cloudflare.com:3478",
    "stun:stun.l.google.com:19302",
    "stun:stun1.l.google.com:19302",
    "stun:stun.voip.blackberry.com:3478",
    "stun:stun.antisip.com:3478",
    "stun:stun.flashdance.cx:3478",
  ];
  const MAX_STUN_SERVERS = 24;
  const STUN_STORAGE_KEY = "garnyds.stun.v1";
  const IP_STATUS_UNKNOWN_TEXT =
    "IP не определён (UPnP и STUN недоступны) — добавьте рабочий STUN-сервер в настройках ниже или откройте порты 8000–8002 вручную";
  const JOIN_HINT_TEXT =
    "Код комнаты (15 символов) присылает хост: адрес и порт в приглашении не передаются, они восстанавливаются из кода. Пароль нужен, только если хост его задал. В браузере подтвердите локальный сертификат.";
  const MEMO_HINT_TEXT =
    "Код комнаты работает и в домашней сети, и через интернет (при включённом UPnP). При «сером» IP (CGNAT) включите программу виртуальной локальной сети (или встроенный режим Виртуальная LAN): код выдаётся уже для адреса виртуальной сети.";

  const $ = (id) => document.getElementById(id);

  // -------------------------------- Элементы -------------------------------- //
  const ui = {
    home: $("home-screen"),
    call: $("call-screen"),
    nameInput: $("name-input"),
    roomCodeInput: $("room-code-input"),
    hostPasswordInput: $("room-password-input"),
    joinPasswordInput: $("join-password-input"),
    ipSelect: $("ip-select"),
    copyCodeBtn: $("copy-code-btn"),
    copyCodeLabel: $("copy-code-label"),
    copyLinkBtn: $("copy-link-btn"),
    copyLinkLabel: $("copy-link-label"),
    copyLinkV6Btn: $("copy-link-v6-btn"),
    copyLinkV6Label: $("copy-link-v6-label"),
    ipv6Hint: $("ipv6-hint"),
    roomCodeNote: $("room-code-note"),
    roomCodeValue: $("room-code-value"),
    hostHint: $("host-hint"),
    joinHint: $("join-hint"),
    nameHint: $("name-hint"),
    startHostBtn: $("start-host-btn"),
    joinBtn: $("join-btn"),
    localNetInfo: $("local-net-info"),
    localStatusDot: $("local-status-dot"),
    appVersion: $("app-version"),
    appVersionNote: $("app-version-note"),
    updateBtn: $("update-btn"),
    updateDot: $("update-dot"),
    updateModal: $("update-modal"),
    updateTitle: $("update-title"),
    updateCloseX: $("update-close-x"),
    updateCloseBtn: $("update-close-btn"),
    updateCheckBtn: $("update-check-btn"),
    updateInstallBtn: $("update-install-btn"),
    updateLead: $("update-lead"),
    updateProgress: $("update-progress"),
    updateProgressFill: $("update-progress-fill"),
    updateProgressText: $("update-progress-text"),
    updateStateText: $("update-state"),
    updateNotes: $("update-notes"),
    updateReleaseLink: $("update-release-link"),
    brandLogo: $("brand-logo"),
    brandLogoImg: $("brand-logo-img"),
    statusPill: $("status-pill"),
    statusDot: $("status-dot"),
    statusText: $("status-text"),
    peerCount: $("peer-count"),
    inviteBtn: $("invite-btn"),
    inviteModal: $("invite-modal"),
    inviteHint: $("invite-hint"),
    inviteCode: $("invite-code"),
    inviteCodeCopy: $("invite-code-copy"),
    inviteLinksBlock: $("invite-links"),
    inviteLinkPrimary: $("invite-link-primary"),
    inviteLinkPrimaryCopy: $("invite-link-primary-copy"),
    inviteLinkSecondaryRow: $("invite-link-secondary-row"),
    inviteLinkSecondary: $("invite-link-secondary"),
    inviteLinkSecondaryCopy: $("invite-link-secondary-copy"),
    inviteLinkHint: $("invite-link-hint"),
    inviteCloseBtn: $("invite-close-btn"),
    browserLinkBtn: $("browser-link-btn"),
    browserWarnModal: $("browser-warn-modal"),
    browserWarnForm: $("browser-warn-form"),
    browserWarnUrl: $("browser-warn-url"),
    browserWarnHint: $("browser-warn-hint"),
    browserWarnCancel: $("browser-warn-cancel"),
    browserWarnContinue: $("browser-warn-continue"),
    browserWarnCopy: $("browser-warn-copy"),
    browserWarnOpen: $("browser-warn-open"),
    grid: $("peer-grid"),
    localCard: $("local-card"),
    localVideo: $("local-video"),
    localName: $("local-name"),
    localAvatar: $("local-avatar"),
    localSpeak: $("local-speak"),
    localMutedBadge: $("local-muted-badge"),
    micBtn: $("mic-btn"),
    micCaption: $("mic-caption"),
    camBtn: $("cam-btn"),
    camCaption: $("cam-caption"),
    noiseBtn: $("noise-btn"),
    noiseCaption: $("noise-caption"),
    cameraSelect: $("camera-select"),
    switchCamBtn: $("switch-cam-btn"),
    micSelect: $("mic-select"),
    switchMicBtn: $("switch-mic-btn"),
    screenBtn: $("screen-btn"),
    screenCaption: $("screen-caption"),
    chatToggleBtn: $("chat-toggle-btn"),
    chatToggleBadge: $("chat-toggle-badge"),
    chatPanel: $("chat-panel"),
    chatLog: $("chat-log"),
    chatEmpty: $("chat-empty"),
    chatBadge: $("chat-badge"),
    chatInput: $("chat-input"),
    chatSendBtn: $("chat-send-btn"),
    chatStatus: $("chat-status"),
    attachBtn: $("attach-btn"),
    fileInput: $("file-input"),
    chatMenu: $("chat-menu"),
    inputMenu: $("input-menu"),
    chatDrop: $("chat-drop"),
    chatDropHint: $("chat-drop-hint"),
    stage: $("stage"),
    stageVideo: $("stage-video"),
    stageName: $("stage-name"),
    stageClose: $("stage-close"),
    stageFullscreen: $("stage-fullscreen"),
    stageFullscreenLabel: $("stage-fullscreen-label"),
    localExpandBtn: $("local-expand-btn"),
    localHint: $("local-hint"),
    hangupBtn: $("hangup-btn"),
    audioRouteBtn: $("audio-route-btn"),
    audioRouteCaption: $("audio-route-caption"),
    gamesToggleBtn: $("games-toggle-btn"),
    gamesScreen: $("games-screen"),
    gamesWindow: $("games-window"),
    gamesCloseBtn: $("games-close-btn"),
    gamesMinBtn: $("games-min-btn"),
    gamesRefreshBtn: $("games-refresh-btn"),
    // Своя шапка безрамочного окна партии (?mini=1): перетаскивание, свернуть,
    // закрыть и ручка размера в правом нижнем углу.
    gameMiniBar: $("game-mini-bar"),
    gameMiniDrag: $("game-mini-drag"),
    gameMiniBarTitle: $("game-mini-bar-title"),
    miniWinMin: $("mini-win-min"),
    miniWinClose: $("mini-win-close"),
    miniWinResize: $("mini-win-resize"),
    gamesBoardArea: $("games-board-area"),
    gameMini: $("game-mini"),
    gameMiniTitle: $("game-mini-title"),
    gameMiniTable: $("game-mini-table"),
    gameMiniStatus: $("game-mini-status"),
    gameMiniExpand: $("game-mini-expand"),
    gamesSubtitle: $("games-subtitle"),
    gamesCatalog: $("games-catalog"),
    gamesCreate: $("games-create"),
    gamesTables: $("games-tables"),
    gamesPlaceholder: $("games-placeholder"),
    gamesTableView: $("games-table-view"),
    gamesTableTitle: $("games-table-title"),
    gamesTableSub: $("games-table-sub"),
    gamesTableButtons: $("games-table-buttons"),
    gamesSeats: $("games-seats"),
    gamesArena: $("games-arena"),
    gamesStatus: $("games-status"),
    gamesBoard: $("games-board"),
    gamesActions: $("games-actions"),
    gamesLog: $("games-log"),
    gamesRules: $("games-rules"),
    gamesRulesTitle: $("games-rules-title"),
    gamesRulesSub: $("games-rules-sub"),
    gamesRulesBody: $("games-rules-body"),
    gamesRulesClose: $("games-rules-close"),
    callMain: $("call-main"),
    cinemaToggleBtn: $("cinema-toggle-btn"),
    cinemaPanel: $("cinema-panel"),
    cinemaCloseBtn: $("cinema-close-btn"),
    cinemaSoloRoomBtn: $("cinema-solo-room-btn"),
    cinemaPipBtn: $("cinema-pip-btn"),
    cinemaUrlInput: $("cinema-url-input"),
    cinemaLoadBtn: $("cinema-load-btn"),
    cinemaStopBtn: $("cinema-stop-btn"),
    cinemaFileBtn: $("cinema-file-btn"),
    cinemaFileInput: $("cinema-file-input"),
    cinemaCatalogBtn: $("cinema-catalog-btn"),
    cinemaCatalog: $("cinema-catalog"),
    cinemaCatalogWindow: $("cinema-catalog-window"),
    cinemaCatalogInput: $("cinema-catalog-input"),
    cinemaCatalogSearchBtn: $("cinema-catalog-search-btn"),
    cinemaCatalogCloseBtn: $("cinema-catalog-close-btn"),
    cinemaCatalogFavbar: $("cinema-catalog-favbar"),
    cinemaCatalogFavoriteChip: $("cinema-catalog-favorite-chip"),
    cinemaCatalogFavoriteCount: $("cinema-catalog-favorite-count"),
    cinemaCatalogChips: $("cinema-catalog-chips"),
    cinemaCatalogModes: $("cinema-catalog-modes"),
    cinemaCatalogKinds: $("cinema-catalog-kinds"),
    cinemaCatalogControls: $("cinema-catalog-controls"),
    cinemaCatalogSort: $("cinema-catalog-sort"),
    cinemaCatalogSortWrap: $("cinema-catalog-sort-wrap"),
    cinemaCatalogYear: $("cinema-catalog-year"),
    cinemaCatalogYearWrap: $("cinema-catalog-year-wrap"),
    cinemaCatalogGenre: $("cinema-catalog-genre"),
    cinemaCatalogGenreWrap: $("cinema-catalog-genre-wrap"),
    cinemaCatalogNoTrailers: $("cinema-catalog-no-trailers"),
    cinemaCatalogStatus: $("cinema-catalog-status"),
    cinemaCatalogGrid: $("cinema-catalog-grid"),
    cinemaCatalogMore: $("cinema-catalog-more"),
    cinemaCatalogMoreBtn: $("cinema-catalog-more-btn"),
    cinemaCatalogMoreCount: $("cinema-catalog-more-count"),
    cinemaHistoryBtn: $("cinema-history-btn"),
    cinemaResumeBtn: $("cinema-resume-btn"),
    cinemaResumeLabel: $("cinema-resume-label"),
    cinemaHistory: $("cinema-history"),
    cinemaSearchHistoryList: $("cinema-search-history"),
    cinemaWatchHistoryList: $("cinema-watch-history"),
    cinemaSearchHistoryClearBtn: $("cinema-search-history-clear"),
    cinemaWatchHistoryClearBtn: $("cinema-watch-history-clear"),
    cinemaDetails: $("cinema-details"),
    cinemaDetailsTitle: $("cinema-details-title"),
    cinemaDetailsBack: $("cinema-details-back"),
    cinemaDetailsPoster: $("cinema-details-poster"),
    cinemaDetailsMeta: $("cinema-details-meta"),
    cinemaDetailsKind: $("cinema-details-kind"),
    cinemaDetailsFacts: $("cinema-details-facts"),
    cinemaDetailsOverview: $("cinema-details-overview"),
    cinemaDetailsVoiceWrap: $("cinema-details-voice-wrap"),
    cinemaDetailsVoice: $("cinema-details-voice"),
    cinemaDetailsSeasonWrap: $("cinema-details-season-wrap"),
    cinemaDetailsSeason: $("cinema-details-season"),
    cinemaDetailsEpisodeWrap: $("cinema-details-episode-wrap"),
    cinemaDetailsEpisode: $("cinema-details-episode"),
    cinemaDetailsQualityWrap: $("cinema-details-quality-wrap"),
    cinemaDetailsQuality: $("cinema-details-quality"),
    cinemaDetailsEpisodes: $("cinema-details-episodes"),
    cinemaDetailsEpisodesTitle: $("cinema-details-episodes-title"),
    cinemaDetailsEpisodesList: $("cinema-details-episodes-list"),
    cinemaDetailsPlay: $("cinema-details-play"),
    cinemaDetailsFav: $("cinema-details-fav"),
    cinemaDetailsNotice: $("cinema-details-notice"),
    cinemaVariants: $("cinema-variants"),
    cinemaVariantsTitle: $("cinema-variants-title"),
    cinemaVariantsVoiceWrap: $("cinema-variants-voice-wrap"),
    cinemaVariantsVoice: $("cinema-variants-voice"),
    cinemaVariantsSeasonWrap: $("cinema-variants-season-wrap"),
    cinemaVariantsSeason: $("cinema-variants-season"),
    cinemaVariantsEpisodeWrap: $("cinema-variants-episode-wrap"),
    cinemaVariantsEpisode: $("cinema-variants-episode"),
    cinemaVariantsQualityWrap: $("cinema-variants-quality-wrap"),
    cinemaVariantsQuality: $("cinema-variants-quality"),
    // Дорожки фильма с диска: звук (выбирает ведущий) и субтитры (у каждого свои).
    cinemaTracks: $("cinema-tracks"),
    cinemaAudioWrap: $("cinema-audio-wrap"),
    cinemaAudioSelect: $("cinema-audio-select"),
    cinemaSubtitlesWrap: $("cinema-subtitles-wrap"),
    cinemaSubtitlesSelect: $("cinema-subtitles-select"),
    cinemaStage: $("cinema-stage"),
    cinemaVideo: $("cinema-video"),
    cinemaSoundBtn: $("cinema-sound-btn"),
    cinemaVideoExpand: $("cinema-video-expand"),
    cinemaEmpty: $("cinema-empty"),
    cinemaFlash: $("cinema-flash"),
    cinemaStatus: $("cinema-status"),
    cinemaNow: $("cinema-now"),
    cinemaSourceWrap: document.querySelector(".cinema-source"),
    keepAliveAudio: $("keep-alive-audio"),
    cinemaWaiting: $("cinema-waiting"),
    cinemaWaitingText: $("cinema-waiting-text"),
    cinemaVolumeWrap: $("cinema-volume-wrap"),
    cinemaVolume: $("cinema-volume"),
    cinemaSeekWrap: $("cinema-seek-wrap"),
    cinemaSeek: $("cinema-seek"),
    cinemaTime: $("cinema-time"),
    fxCanvas: $("fx-canvas"),
    toast: $("toast"),
    overlay: $("overlay"),
    overlayTitle: $("overlay-title"),
    overlayText: $("overlay-text"),
    overlayRetry: $("overlay-retry"),
    overlayClose: $("overlay-close"),
    upnpPanel: $("upnp-panel"),
    upnpDot: $("upnp-dot"),
    upnpHint: $("upnp-hint"),
    upnpDiagnoseBtn: $("upnp-diagnose-btn"),
    upnpAdvice: $("upnp-advice"),
    upnpRetryBtn: $("upnp-retry-btn"),
    upnpPill: $("upnp-pill"),
    upnpPillText: $("upnp-pill-text"),
    stunDetails: $("stun-details"),
    stunList: $("stun-list"),
    stunInput: $("stun-input"),
    stunAddBtn: $("stun-add-btn"),
    stunResetBtn: $("stun-reset-btn"),
    stunHint: $("stun-hint"),
    stunCount: $("stun-count"),
    stunHost: $("stun-host"),
    memoHint: $("net-memo"),
    addrDetails: $("addr-details"),
    netAccDot: $("net-acc-dot"),
    netAccNote: $("net-acc-note"),
    guestNote: $("guest-mode-note"),
    chatCloseBtn: $("chat-close-btn"),
    chatSoundBtn: $("chat-sound-btn"),
    gamesSoundBtn: $("games-sound-btn"),
    lanBtn: $("lan-btn"),
    lanPill: $("lan-pill"),
    lanPillText: $("lan-pill-text"),
    localLanIp: $("local-lan-ip"),
    lanModal: $("lan-modal"),
    lanExePath: $("lan-exe-path"),
    lanRelay: $("lan-relay"),
    lanError: $("lan-error"),
    lanPickBtn: $("lan-pick-btn"),
    lanCancelBtn: $("lan-cancel-btn"),
    localHostBadge: $("local-host-badge"),
    bansBtn: $("bans-btn"),
    bansCount: $("bans-count"),
    bansModal: $("bans-modal"),
    bansList: $("bans-list"),
    bansEmpty: $("bans-empty"),
    bansCloseBtn: $("bans-close-btn"),
    guideBtn: $("guide-btn"),
    themeBtn: $("theme-btn"),
    langBtn: $("lang-btn"),
    avatarPicker: $("avatar-picker"),
    perfBtn: $("perf-btn"),
    perfText: $("perf-text"),
    perfAutoInput: $("perf-auto-input"),
    guideModal: $("guide-modal"),
    guideCloseX: $("guide-close-x"),
    guideCloseBtn: $("guide-close-btn"),
    guideStartBtn: $("guide-start-btn"),
    // Почта: кнопки шапки и комнаты, модалки настроек и отправки друзьям.
    mailTopBtn: $("mail-top-btn"),
    mailTopDot: $("mail-top-dot"),
    emailSettingsModal: $("email-settings-modal"),
    emailSettingsCloseX: $("email-settings-close-x"),
    emailAddressInput: $("email-address-input"),
    emailPasswordInput: $("email-password-input"),
    emailIncomingInput: $("email-incoming-input"),
    emailAutoInput: $("email-auto-input"),
    emailSaveBtn: $("email-save-btn"),
    emailTestBtn: $("email-test-btn"),
    emailSearchBtn: $("email-search-btn"),
    emailSearchHomeBtn: $("email-search-home-btn"),
    emailHelpBtn: $("email-help-btn"),
    emailStatusText: $("email-status-text"),
    emailStatusPill: $("email-status-pill"),
    emailFriendsList: $("email-friends-list"),
    emailFriendName: $("email-friend-name"),
    emailFriendEmail: $("email-friend-email"),
    emailFriendAddBtn: $("email-friend-add-btn"),
    emailHelpModal: $("email-help-modal"),
    emailHelpCloseX: $("email-help-close-x"),
    emailHelpCloseBtn: $("email-help-close-btn"),
    emailInviteModal: $("email-invite-modal"),
    emailInviteFrom: $("email-invite-from"),
    emailInviteCode: $("email-invite-code"),
    emailInvitePassword: $("email-invite-password"),
    emailInviteJoinBtn: $("email-invite-join-btn"),
    emailInviteCloseBtn: $("email-invite-close-btn"),
    emailInviteRoomBtn: $("email-invite-room-btn"),
    emailSendModal: $("email-send-modal"),
    emailSendCloseX: $("email-send-close-x"),
    emailSendList: $("email-send-list"),
    emailSendHint: $("email-send-hint"),
    homeGamesBtn: $("home-games-btn"),
    homeCinemaBtn: $("home-cinema-btn"),
    homeGamesHint: $("home-games-hint"),
    homeQuick: document.querySelector(".home-quick"),
    // Картинки чата: превью открываются во встроенном просмотрщике.
    imageViewer: $("image-viewer"),
    imageViewerStage: $("image-viewer-stage"),
    imageViewerImg: $("image-viewer-img"),
    imageViewerCaption: $("image-viewer-caption"),
    imageViewerFull: $("image-viewer-full"),
    imageViewerRestore: $("image-viewer-restore"),
    imageViewerSave: $("image-viewer-save"),
    imageViewerClose: $("image-viewer-close"),
  };
  // -------------------------------- Состояние ------------------------------- //
  const state = {
    mode: "idle",
    inCall: false,
    // Выбранная тема интерфейса: "auto" (как в системе), "dark" или "light".
    theme: "auto",
    // Язык интерфейса: "auto" (как в системе), "ru" или "en". langResolved —
    // язык, который реально применён сейчас (нужен для подписей).
    lang: "auto",
    langResolved: "ru",
    // Выбранная аватарка: null — «Авто» (случайная), иначе номер 0..7.
    avatarChoice: null,
    // Аватарка, назначенная сервером комнаты (когда выбран режим «Авто»).
    avatarIndex: null,
    // Оболочка смартфонного приложения (Android WebView): включает мобильную
    // раскладку и скрывает то, что на телефоне недоступно.
    androidShell: false,
    isHost: false,
    hostId: "",
    bans: [],
    bansOpen: false,
    e2eeKey: null,
    e2eeReady: false,
    e2eePassword: "",
    peerId: null,
    name: DEFAULT_NAME,
    ws: null,
    peers: new Map(),
    // Картинки чата (скриншоты, вставка из буфера): imageId -> {line, url}.
    // Байты живут в памяти сервера комнаты и как objectURL вкладки — на диск
    // ничего не пишется. Держим только последние CHAT_IMAGE_LIMIT штук.
    chatImages: new Map(),
    chatImageOrder: [],
    viewerImage: "",
    localStream: null,
    micOn: true,
    // Камера по умолчанию выключена: видеотрек запрашивается только тогда,
    // когда человек сам нажимает кнопку камеры (иначе кадр мелькает при входе).
    camOn: false,
    // Направление камеры на телефоне: null — как выберет система. Удержание
    // кнопки камеры переключает между "user" и "environment".
    cameraFacing: null,
    noiseMode: "smart",
    maxPeers: MAX_PEERS,
    network: null,
    ipStatus: null,
    ipPending: null,
    stunServers: [],
    stunHost: null,
    stunPending: null,
    version: null,
    addressPinned: false,
    roomAddress: "",
    joinIp: "",
    joinPort: DEFAULT_PORT,
    joinPassword: "",
    reconnectAttempts: 0,
    reconnectTimer: 0,
    allowSelf: false,
    inviteHandled: false,
    pendingJoin: null,
    lastCode: "",
    roomCode: "",
    roomCodeAddress: "",
    leaving: false,
    welcomed: false,
    pendingSignals: [],
    mutedPeers: new Set(),
    audioContext: null,
    notifyAudio: null,
    gameAudio: null,
    gameBus: null,
    gameNoise: null,
    gameSoundPrev: null,
    gameSoundPlays: 0,
    upnpDiagnose: null,
    upnpDiagnosePending: null,
    denoise: null,
    denoiseError: "",
    denoiseWasm: null,
    workletReady: false,
    analysers: new Map(),
    speakingUntil: new Map(),
    meterTimer: 0,
    // Звук звонка в APK: «speaker» — основной динамик, «earpiece» — «у уха».
    audioRoute: "speaker",
    audioRouteWanted: "speaker",
    audioRouteTimers: [],
    blockedAudio: [],
    cameraId: "",
    micId: "",
    screenOn: false,
    screenStream: null,
    screenAudioTrack: null,
    screenAudioSendTrack: null,
    screenAudioLevel: null,
    screenAudioSilent: false,
    screenClean: null,
    screenCleanWorklet: false,
    cameraTrack: null,
    stageId: null,
    appFullscreen: false,
    rulesOpen: false,
    celebrated: "",
    chatOpen: true,
    chatUnread: 0,
    chatAutoCollapsed: false,
    keepAliveContext: null,
    keepAliveNodes: null,
    keepAliveAudioOn: false,
    micRestoring: false,
    micWatchTimer: null,
    silentWav: "",
    pingTimer: null,
    peerPings: new Map(),
    wakeLock: null,
    sharePort: 0,
    roomPort: 0,
    sharedFiles: [],
    // Адрес сервера комнаты: единственный источник ссылок на файлы.
    roomBase: "",
    upnp: null,
    upnpPending: null,
    gamesOpen: false,
    // Зал свёрнут в мини-окно: стол продолжает опрашиваться, а экран зала скрыт.
    gamesMinimized: false,
    gamesCatalog: [],
    gamesTables: [],
    gamesTablesSig: "",
    gameTable: null,
    // Стол, от которого игрок отошёл «К списку»: он ещё живёт на сервере,
    // но сам не должен открываться заново от сообщений WebSocket.
    gameDetached: "",
    gameBusy: false,
    gameSelection: null,
    gameTransfer: false,
    gameCvetColorCard: null,
    gamePlacement: null,
    gameDraw: [],
    gameRaise: null,
    gameRaiseRaw: null,
    gameRaiseError: "",
    gameRaiseFocus: false,
    gameRaiseCaret: null,
    gameTrumpPrev: null,
    // Анимации ходов: снимок DOM и доски перед перерисовкой и подсветка хода.
    gameAnimPrev: null,
    gameAnimRun: null,
    gameAnimLast: null,
    gamePeer: "",
    // Опрос открытого стола: в «Играх без комнаты» WebSocket-рассылки нет,
    // поэтому ходы ботов подтягиваются запросом к локальному серверу.
    gamePoll: { id: "", timer: 0, sig: "", errors: 0, active: false },
    // Партия в отдельном компактном окне поверх всех окон (настольное окно).
    // gameMiniWindow — эта страница открыта в таком окне (?mini=1&table=…),
    // gamesMiniNative — номер стола, который сейчас показан в отдельном окне
    // (знает главное окно), gameMiniSig — снимок стола для опроса окна партии.
    gameMiniWindow: false,
    gameMiniTable: "",
    // Ключ окна в главном окне: номер стола или "lobby" (окно игрового зала).
    gameMiniKey: "",
    gamesMiniNative: "",
    // В главном окне: открыто ли отдельное окно игрового зала (без стола).
    gamesMiniLobby: false,
    gameMiniSig: "",
    gamesMiniPoll: { timer: 0, errors: 0, lobbyTimer: 0 },
    gameForm: { gameId: "", players: 0, bots: 0, botLevel: "medium", options: {} },
    cinemaOpen: false,
    cinemaFullscreen: false,
    // Панель кинозала свёрнута, но фильм в комнате продолжает идти:
    // «Кинозал» просто возвращает окно, трансляция не останавливается.
    cinemaMini: false,
    // Автономный кинозал: фильм без комнаты, «Кинозал» занимает весь экран.
    cinemaSolo: false,
    // Смартфон: приложение свёрнуто в системное мини-окно Android (PiP).
    cinemaPipNative: false,
    cinemaSource: {
      kind: "",
      provider: "",
      fileId: "",
      url: "",
      link: "",
      title: "",
      transcode: false,
      duration: 0,
      audio: 0,
      audioTracks: [],
      subtitleTracks: [],
    },
    // Субтитры зритель выбирает только себе: -1 — выключены.
    cinemaSubtitles: -1,
    cinemaClock: null,
    cinemaPending: null,
    // Перекодированный фильм: sid процесса ffmpeg и смещение потока.
    cinemaTranscode: { active: false, sid: "", offset: 0, duration: 0 },
    cinemaHls: null,
    cinemaWaiting: false,
    cinemaLeaderId: null,
    cinemaLeaderName: "",
    cinemaApplyUntil: 0,
    cinemaVolume: 1,
    // Приглушение фильма под голос собеседника: level — текущий множитель
    // громкости (1 — обычная громкость, 0.35 — приглушено), voices — речевой
    // детектор по участникам (key → { until, runSince, floor }).
    cinemaDuck: { level: 1, voices: new Map() },
    // Автозапуск со звуком заблокирован браузером (WebView2 в приложении тоже):
    // показываем кнопку «Включить звук», громкость зрителя при этом не трогаем.
    cinemaSoundBlocked: false,
    cinemaSoundWatch: false,
    // Онлайн-каталог «Кинозала»: поиск по Rutube, VK Видео, HDVB и Kodik.
    cinemaCatalogOpen: false,
    // История каталога: последние запросы и открытые фильмы (localStorage).
    cinemaHistoryOpen: false,
    cinemaSearchHistory: [],
    cinemaWatchHistory: [],
    // Избранные фильмы каталога: список живёт и в localStorage, и на сервере
    // (cinema-favorites.json). cinemaFavoritesOpen — открыта ли вкладка
    // «Избранное»: сетка окна показывает тогда только сохранённые фильмы.
    cinemaFavorites: [],
    cinemaFavoritesOpen: false,
    // Момент последней записи места просмотра: timeupdate не чаще раза в 5 с.
    cinemaProgressAt: 0,
    cinemaCatalogSource: "",
    // Порядок выдачи каталога: fresh (сначала свежие), published_ts (по дате
    // заливки на сайт), views (по просмотрам на сайте), duration, title.
    cinemaCatalogSort: "fresh",
    // Фильтр «Без трейлеров (> 40 мин)»: скрывает трейлеры и короткие ролики.
    cinemaCatalogNoTrailers: false,
    // Витрина Rutube: показывается при пустом поле поиска. mode — popular
    // (популярное) или new (новинки), decade — десятилетие («1990»…), genre —
    // жанр строчными («комедия»), kind — вид карточки (movie/serial/…).
    cinemaCatalogFeatured: false,
    cinemaCatalogMode: "popular",
    cinemaCatalogDecade: "",
    cinemaCatalogGenre: "",
    cinemaCatalogKind: "",
    // Витрина по умолчанию держит 100 карточек: featuredLimit — сколько
    // запрошено сейчас, featuredTotal — сколько всего нашлось по фильтрам
    // (ответ сервера), по ним кнопка «Показать ещё» решает, есть ли что
    // догружать. moreLoading — идёт догрузка следующей сотни,
    // keepScroll — сетку не дёргаем к началу при догрузке.
    cinemaCatalogFeaturedLimit: 0,
    cinemaCatalogFeaturedTotal: 0,
    cinemaCatalogMoreLoading: false,
    cinemaCatalogKeepScroll: false,
    // Сколько карточек каждого вида нашлось в поиске (ответ сервера):
    // по ним строка чипов показывает только встретившиеся виды.
    cinemaCatalogKindCounts: {},
    // Строка статуса на время поиска: «Ищу по всем источникам: …».
    cinemaCatalogNotice: "",
    // Номер последнего запроса каталога: поздний ответ витрины не должен
    // перетирать поиск, начатый позже, и наоборот.
    cinemaCatalogTicket: 0,
    cinemaCatalogQuery: "",
    cinemaCatalogItems: [],
    cinemaCatalogSources: [],
    cinemaCatalogErrors: {},
    cinemaCatalogLoading: false,
    cinemaCatalogError: "",
    // Выбранный в каталоге фильм до нажатия «Включить для всех»: карточка,
    // варианты просмотра и выбранные озвучка/сезон/серия/качество.
    cinemaCatalogPick: null,
    // Кинозал: текущий фильм каталога с вариантами — селекторы над плеером
    // переключают качество и озвучку с сохранением времени просмотра.
    cinemaCurrent: null,
    guestView: false,
    // Окно «Доступно новое обновление» само всплывает один раз за запуск:
    // фоновая проверка нашла новую версию — показываем её человеку.
    updateAutoShown: false,
    // Экономия ресурсов: auto — следить за играми, manual — включено вручную,
    // active — режим реально работает сейчас.
    perf: {
      auto: true,
      manual: false,
      active: false,
      game: "",
      reason: "",
      // Режим шумодава до экономии: после неё умный шумодав возвращается сам.
      noiseBefore: "",
      timer: 0,
    },
    // Почта: серверные настройки (без пароля), найденное приглашение и опрос.
    email: {
      config: null,
      invite: null,
      pollTimer: 0,
      busy: false,
      // Поиск стоял на паузе из-за входа в комнату: после выхода продолжим.
      roomResume: false,
    },
    mobile: false,
    shell: false,
    lanEnabled: false,
    lanBusy: false,
    lanPending: false,
    lanInfo: null,
    lanIps: {},
    lanSelfIp: "",
    lanPoll: 0,
    lanPicking: false,
  };

  // --------------------------- Окружение и адаптив --------------------------- //
  // Гость, открывший ссылку во внешнем браузере, видит только «Подключиться».
  const LOOPBACK_HOSTS = ["127.0.0.1", "localhost", "::1", "[::1]", "0.0.0.0"];
  const GUEST_STORE_KEY = "garnyds.guest.v1";

  function isLoopbackHost(host) {
    return LOOPBACK_HOSTS.indexOf(String(host || "").toLowerCase()) >= 0;
  }

  function isNativeShell() {
    return Boolean(window.pywebview);
  }

  // Смартфонная оболочка: страницу открыло приложение (Android WebView), а не
  // браузер. Параметр shell=android подставляет MainActivity, поэтому оболочка
  // известна сразу, ещё до первого запроса к серверу.
  function isAndroidShell() {
    if (window.__GARNYDS_SHELL__ === "android") {
      return true;
    }
    try {
      const shell = new URLSearchParams(window.location.search).get("shell");
      return String(shell || "").toLowerCase() === "android";
    } catch (error) {
      return false;
    }
  }

  // Гостевой режим: страница открыта во внешнем браузере (не в окне pywebview)
  // и не с локального адреса. Только тогда адрес берётся из адресной строки.
  function isBrowserGuest() {
    if (isNativeShell()) {
      return false;
    }
    const host = String(window.location.hostname || "").toLowerCase();
    if (!host || isLoopbackHost(host)) {
      return false;
    }
    return true;
  }

  function isMobileDevice() {
    const ua = String(navigator.userAgent || "");
    return /Android|iPhone|iPad|iPod|Windows Phone|IEMobile|Opera Mini|Mobile Safari/i.test(ua);
  }

  function isMobileLayout() {
    if (isMobileDevice()) {
      return true;
    }
    const coarse = Boolean(window.matchMedia && window.matchMedia("(pointer: coarse)").matches);
    const narrow = Boolean(window.matchMedia && window.matchMedia("(max-width: 768px)").matches);
    return coarse && narrow;
  }

  // Хост комнаты — окно приложения или локальный адрес. Гость во внешнем
  // браузере только смотрит и общается: экран, файлы, виртуальная LAN и баны
  // остаются в распоряжении хоста.
  function roomHost() {
    return !state.guestView;
  }

  function applyHostRestrictions() {
    const host = roomHost();
    if (document.body) {
      document.body.classList.toggle("is-room-host", host);
      document.body.classList.toggle("is-room-guest", !host);
    }
    // Кнопка «Друзья» зависит от роли в комнате, а не только от окна.
    syncEmailRoomButton();
    if (host) {
      return;
    }
    ["screen-btn", "lan-btn", "attach-btn", "cinema-file-btn", "bans-btn"].forEach((id) => {
      const node = $(id);
      if (node) {
        node.hidden = true;
        node.setAttribute("aria-hidden", "true");
      }
    });
    if (ui.cinemaFileInput) {
      ui.cinemaFileInput.disabled = true;
    }
  }

  // Смартфонное приложение (APK): в нём нет демонстрации экрана, виртуальной LAN
  // (она собрана под Windows) и выбора файлов с диска компьютера. Передача файлов
  // из памяти телефона и ссылка на видео в кинозале остаются.
  // Простая памятка для телефона: без терминов «IPv6/UPnP/роутер/порт» — всё
  // сводится к коду комнаты. На компьютере остаётся полный гайд из index.html.
  const MOBILE_GUIDE_HTML = [
    '<p class="guide-lead">Никакой регистрации и серверов. Вы создаёте комнату прямо у себя на компьютере или телефоне и отправляете другу код или ссылку.</p>',
    '<section class="guide-step"><h4><span class="guide-num">1</span> Создайте комнату</h4><p>Введите своё имя и нажмите «Войти в комнату» (при первом запуске разрешите доступ к микрофону и камере).</p></section>',
    '<section class="guide-step"><h4><span class="guide-num">2</span> Пригласите друга</h4><p>Нажмите «Скопировать код комнаты» (или «Скопировать ссылку») и отправьте другу в любом мессенджере.</p></section>',
    '<section class="guide-step"><h4><span class="guide-num">3</span> Друг подключается</h4><p>Друг открывает GarnyDS, вводит своё имя, вставляет ваш код и нажимает «Подключиться».</p></section>',
    '<section class="guide-block"><h4>Что нужно для работы</h4><ul><li>Стабильный интернет или общий домашний Wi-Fi.</li></ul></section>',
    '<section class="guide-block"><h4>Приглашения по почте</h4><p>Приглашение можно отправить другу письмом, а можно принимать такие письма от друзей. Нужен «пароль приложения» почты — обычный пароль не подойдёт.</p><p>Настройка: кнопка «Почта» в шапке окна → введите адрес почты и пароль приложения → «Сохранить» → «Проверить почту». Там же добавьте друзей в список: письма принимаются только от них.</p><p>Отправка: войдите в комнату и нажмите «Друзья» в нижней панели — приглашение с кодом комнаты уйдёт выбранному другу.</p><p>Приём: включите «Искать приглашения в письмах», закройте окно и нажмите на главном экране «🔍 Искать приглашение». Программа 10 минут проверяет «Входящие» и «Спам»: письмо от друга из списка открывает комнату сразу. Если нужного письма нет — откройте «Спам» в почте и нажмите «Не спам».</p></section>',
    '<section class="guide-block"><h4>Если не подключается</h4><ul><li>Создатель комнаты должен держать программу открытой — пока он в комнате, комната работает.</li><li>Проверьте, что у обоих есть интернет.</li></ul></section>',
  ].join("");

  function applyMobileShellRestrictions() {
    if (!state.androidShell) {
      return;
    }
    ["screen-btn", "lan-btn", "cinema-file-btn"].forEach((id) => {
      const node = $(id);
      if (node) {
        node.hidden = true;
        node.setAttribute("aria-hidden", "true");
      }
    });
    if (ui.cinemaFileInput) {
      ui.cinemaFileInput.disabled = true;
    }
    if (ui.lanPill) {
      ui.lanPill.hidden = true;
    }
    if (ui.audioRouteBtn) {
      // Переключение «основной динамик / у уха» есть только в APK: в браузере
      // маршрутом звонка распоряжается сама система.
      const show = Boolean(androidAudioRouteBridge());
      ui.audioRouteBtn.hidden = !show;
      ui.audioRouteBtn.setAttribute("aria-hidden", show ? "false" : "true");
      if (show) {
        syncAudioRouteButton(state.audioRoute);
      }
    }
    if (ui.guideModal) {
      const scroll = ui.guideModal.querySelector(".guide-scroll");
      if (scroll) {
        scroll.innerHTML = MOBILE_GUIDE_HTML;
      }
    }
  }

  function applyEnvironment() {
    state.androidShell = isAndroidShell();
    state.shell = isNativeShell() || state.androidShell;
    state.guestView = isBrowserGuest();
    state.mobile = isMobileLayout() || state.androidShell;
    if (document.body) {
      document.body.classList.toggle("is-guest-view", state.guestView);
      document.body.classList.toggle("is-native-shell", state.shell);
      document.body.classList.toggle("shell-android", state.androidShell);
      document.body.classList.toggle("is-mobile", state.mobile);
    }
    if (ui.guideBtn) {
      // Гайд нужен тому, кто создаёт комнату. Гость по ссылке из браузера
      // сразу попадает в комнату, инструкция ему не нужна — поэтому кнопка
      // показывается одинаково и на компьютере, и в смартфонной оболочке.
      ui.guideBtn.hidden = state.guestView;
    }
    applyMobileShellRestrictions();
    applyHomeQuickLayout();
    return state.guestView;
  }

  // Главное меню на компьютере: в блоке .home-quick остаётся только «Кинозал» —
  // игровой зал на ПК открывается из комнаты, лишняя кнопка только мешала.
  // На смартфоне (shell-android, узкое окно) обе кнопки остаются на месте.
  function applyHomeQuickLayout() {
    const single = !state.androidShell && !state.mobile;
    if (ui.homeGamesBtn) {
      ui.homeGamesBtn.hidden = single;
      ui.homeGamesBtn.setAttribute("aria-hidden", single ? "true" : "false");
    }
    if (ui.homeGamesHint) {
      ui.homeGamesHint.hidden = single;
    }
    if (ui.homeQuick) {
      ui.homeQuick.classList.toggle("is-single", single);
    }
  }

  // --------------------------------- Тема ----------------------------------- //
  // Все цвета темы выводятся из палитры логотипа: «Тёмная» — тёмные оттенки с
  // яркой бирюзой, «Светлая» — светлые оттенки с тёмным текстом, «Авто» —
  // повторяет оформление системы. Выбор запоминается на этом устройстве.
  const THEME_KEY = "garnyds.theme";
  const THEME_ORDER = ["auto", "dark", "light"];
  const THEME_LABELS = { auto: "Авто", dark: "Тёмная", light: "Светлая" };
  const THEME_ICONS = { auto: "🌓", dark: "🌙", light: "☀️" };

  function themeMedia() {
    if (typeof window.matchMedia !== "function") {
      return null;
    }
    try {
      return window.matchMedia("(prefers-color-scheme: dark)");
    } catch (error) {
      return null;
    }
  }

  function readThemeChoice() {
    try {
      const stored = window.localStorage.getItem(THEME_KEY);
      return THEME_ORDER.indexOf(stored) >= 0 ? stored : "auto";
    } catch (error) {
      return "auto";
    }
  }

  function resolveTheme(choice) {
    if (choice === "dark" || choice === "light") {
      return choice;
    }
    const mql = themeMedia();
    return mql && mql.matches === false ? "light" : "dark";
  }

  function applyTheme(choice, options) {
    const opts = options || {};
    const next = THEME_ORDER.indexOf(choice) >= 0 ? choice : "auto";
    const resolved = resolveTheme(next);
    state.theme = next;
    const root = document.documentElement;
    if (root) {
      root.setAttribute("data-theme", resolved);
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) {
      // Цвет строки состояния/адресной строки: тот же, что фон страницы.
      meta.setAttribute("content", resolved === "light" ? "#e8f6f5" : "#081734");
    }
    if (ui.themeBtn) {
      const label = t(THEME_LABELS[next]);
      ui.themeBtn.dataset.themeChoice = next;
      ui.themeBtn.title = t("Тема") + ": " + label + " (" + t("нажмите, чтобы сменить") + ")";
      ui.themeBtn.setAttribute("aria-label", t("Тема") + ": " + label);
      const icon = ui.themeBtn.querySelector(".theme-btn-icon");
      if (icon) {
        icon.textContent = THEME_ICONS[next];
      }
      const text = ui.themeBtn.querySelector(".theme-btn-label");
      if (text) {
        text.textContent = label;
      }
    }
    if (!opts.silent) {
      try {
        window.localStorage.setItem(THEME_KEY, next);
      } catch (error) {
        /* приватный режим браузера может запрещать localStorage */
      }
    }
    return resolved;
  }

  function cycleTheme() {
    const index = Math.max(0, THEME_ORDER.indexOf(state.theme));
    const next = THEME_ORDER[(index + 1) % THEME_ORDER.length];
    const resolved = resolveTheme(next);
    applyTheme(next);
    if (next === "auto") {
      showToast(
        t("Тема") + ": " + t("Авто") + " (" + t(resolved === "light" ? "светлая" : "тёмная") + ")"
      );
    } else {
      showToast(t("Тема") + ": " + t(THEME_LABELS[next]));
    }
  }

  function setupTheme() {
    applyTheme(readThemeChoice(), { silent: true });
    if (ui.themeBtn) {
      ui.themeBtn.addEventListener("click", cycleTheme);
    }
    const mql = themeMedia();
    if (!mql) {
      return;
    }
    const onChange = () => {
      if (state.theme === "auto") {
        applyTheme("auto", { silent: true });
      }
    };
    if (typeof mql.addEventListener === "function") {
      mql.addEventListener("change", onChange);
    } else if (typeof mql.addListener === "function") {
      mql.addListener(onChange);
    }
  }

  // --------------------------------- Язык ----------------------------------- //
  // Интерфейс переводится целиком. Русские подписи в разметке и в коде — это
  // источник, английские лежат в словаре EN_TEXT (ключ — точная русская
  // фраза). «Авто» повторяет язык системы: русский интерфейс только для
  // русскоязычных систем, всем остальным — английский. Выбор запоминается
  // на устройстве ключом garnyds.lang.
  const LANG_KEY = "garnyds.lang";
  const LANG_ORDER = ["auto", "ru", "en"];
  const LANG_ICONS = { auto: "🌐", ru: "RU", en: "EN" };

  // Русская фраза -> английская. Разметка и скрипт пишут по-русски, поэтому
  // словарь читается как «перевод строк интерфейса», а не как набор ключей.
  const EN_TEXT = {
    "Авто": "Auto",
    "Случайная аватарка": "Random avatar",
    "Тёмная": "Dark",
    "Светлая": "Light",
    // ---------- главный экран ----------
    "Групповой голосовой и видеочат на 2–8 человек по локальной или виртуальной сети":
      "Group voice and video chat for 2–8 people over a local or virtual network",
    "Как пользоваться": "How to use",
    "Ваше имя": "Your name",
    "Имя видят остальные участники комнаты.": "Other room members can see your name.",
    "Аватарка": "Avatar",
    "Создать комнату": "Create room",
    "Вы — хост": "You are the host",
    "Пароль комнаты (необязательно)": "Room password (optional)",
    "Скопировать код комнаты": "Copy room code",
    "Код комнаты:": "Room code:",
    "Скопировать ссылку (для входа друга через браузер)":
      "Copy link (so a friend can join from a browser)",
    "Скопировать ссылку (IPv6, для входа через браузер)":
      "Copy link (IPv6, to join from a browser)",
    "Настройки сети и IP": "Network and IP settings",
    "проверяю…": "checking…",
    "UPnP: проверяю роутер…": "UPnP: checking the router…",
    "Проверить снова": "Check again",
    "Диагностика": "Diagnostics",
    "Сеть для подключения": "Network for connection",
    "Влияет только на код комнаты и файлы. При «сером» IP используйте программу виртуальной сети (или встроенный режим Виртуальная LAN).":
      "Affects only the room code and files. With a “grey” IP use a virtual network program (or the built-in Virtual LAN mode).",
    "Сетевые серверы (STUN)": "Network servers (STUN)",
    "Встроенный STUN хоста запускается вместе с комнатой":
      "The host's built-in STUN starts together with the room",
    "Встроенный STUN хоста запущен вместе с комнатой":
      "The host's built-in STUN is running with the room",
    "Приглашение работает в домашней сети; для интернета включите UPnP или виртуальную сеть.":
      "Invites work on the home network; for the internet enable UPnP or a virtual network.",
    "Порт открыт на роутере — приглашение работает и из интернета.":
      "The port is open on the router — invites also work from the internet.",
    "Код комнаты работает и в домашней сети, и через интернет (при включённом UPnP). При «сером» IP (CGNAT) включите программу виртуальной локальной сети (или встроенный режим Виртуальная LAN): код выдаётся уже для адреса виртуальной сети.":
      "The room code works both on the home network and over the internet (with UPnP enabled). With a “grey” IP (CGNAT) start a virtual LAN program (or the built-in Virtual LAN mode): the code is then issued for the virtual network address.",
    "виртуальная сеть": "virtual network",
    "Локальная сеть": "Local network",
    "Интернет (внешний IP через UPnP)": "Internet (external IP via UPnP)",
    "Нет доступных адресов": "No addresses available",
    "Добавить": "Add",
    "Сбросить по умолчанию": "Reset to defaults",
    "Список сохраняется автоматически и применяется при определении IP и в iceServers.":
      "The list is saved automatically and used for IP detection and in iceServers.",
    "Экономия ресурсов": "Resource saving",
    "Экономить при запущенной игре": "Save resources while a game is running",
    "Поиск сетевых интерфейсов…": "Scanning network interfaces…",
    "Подключиться к комнате": "Join a room",
    "Вы — гость": "You are a guest",
    "Код комнаты": "Room code",
    "Пароль комнаты": "Room password",
    "Код комнаты выдаёт хост. Пароль нужен, только если хост его задал.":
      "The host issues the room code. A password is needed only if the host set one.",
    "Подключиться": "Join",
    "Игры без комнаты": "Games without a room",
    "Локальный сервер: запуск…": "Local server: starting…",
    "WebRTC Mesh · до 8 участников": "WebRTC Mesh · up to 8 participants",
    "Вход через браузер": "Join from a browser",
    "Ожидание участников…": "Waiting for participants…",
    "Когда на компьютере запущена игра, приложение выключает камеру, анимации и метраж — голос остаётся. Кнопка «Экономия» в комнате включает режим вручную.":
      "When a game is running on the computer, the app turns off the camera, animations and bitrate — voice keeps working. The “Save mode” button in the room turns the mode on manually.",
    "Для приглашения достаточно кода комнаты — адрес в нём не передаётся. Через интернет код работает при включённом UPnP на роутере. При «сером» IP (CGNAT) включите программу виртуальной локальной сети (или встроенный режим Виртуальная LAN): код выдаётся уже для адреса виртуальной сети.":
      "A room code is all you need to invite someone — the address is not passed in it. Over the internet the code works when UPnP is enabled on the router. With a “grey” IP (CGNAT) start a virtual LAN program (or the built-in Virtual LAN mode): the code is then issued for the virtual network address.",
    "Игровой зал открывается сразу: можно сесть за стол с ботами. Для игры с друзьями нужна комната.":
      "The game hall opens right away: you can sit at a table with bots. Playing with friends needs a room.",
    // ---------- комната ----------
    "Пригласить": "Invite",
    "LAN: выкл.": "LAN: off",
    "Экономия": "Save mode",
    "Баны": "Bans",
    "Вы": "You",
    "Хост": "Host",
    "Микрофон включён, камера выключена": "Microphone on, camera off",
    "Кинозал": "Cinema hall",
    "Совместный просмотр во время звонка": "Watch together during the call",
    "Источник не выбран": "No source selected",
    "На весь экран": "Full screen",
    "Свернуть": "Collapse",
    "Включить для всех": "Enable for everyone",
    "Завершить просмотр": "Stop watching",
    "Выбрать файл с ПК": "Choose a file from the PC",
    "Готовлю поток по ссылке…": "Preparing the stream from the link…",
    "Сервер разбирает ссылку и отдаёт прямой поток всем участникам комнаты.":
      "The server resolves the link and serves a direct stream to every room member.",
    "Пауза, запуск и перемотка синхронизируются у всех участников.":
      "Pause, play and seeking are synced for every participant.",
    "K — кинозал · F — на весь экран · Пробел — пауза · ←/→ — ±10 с · Shift+←/→ — ±30 с · ↑/↓ — громкость · M — звук":
      "K — cinema hall · F — full screen · Space — pause · ←/→ — ±10 s · Shift+←/→ — ±30 s · ↑/↓ — volume · M — mute",
    "Микрофон": "Microphone",
    "Камера": "Camera",
    "Шумодав": "Noise gate",
    "Экран": "Screen",
    "Чат": "Chat",
    "Игры": "Games",
    "Вирт. LAN": "Virt. LAN",
    "Завершить": "Leave",
    "Чат комнаты": "Room chat",
    "Сообщения и файлы видят все участники комнаты.":
      "All room members can see messages and files.",
    "Копировать код": "Copy code",
    "Код действует до перезапуска программы на компьютере хоста.":
      "The code is valid until the program restarts on the host computer.",
    "Ссылка для браузера": "Browser link",
    "Копировать (IPv4)": "Copy (IPv4)",
    "Копировать (IPv6)": "Copy (IPv6)",
    "Закрыть": "Close",
    "Отмена": "Cancel",
    "Отменить": "Cancel",
    "Остановить скачивание": "Stop the download",
    "Продолжить": "Continue",
    "Копировать ссылку": "Copy link",
    "Открыть в браузере": "Open in browser",
    "Внимание: раскрытие домашнего IP": "Warning: home IP disclosure",
    "Ссылка с вашим IP-адресом": "Link with your IP address",
    // ---------- гайд ----------
    "Как создать комнату и подключиться": "How to create a room and join",
    "Никакой регистрации и серверов. Вы создаёте комнату прямо у себя на компьютере или телефоне и отправляете другу код или ссылку.":
      "No sign-up and no servers. You create a room right on your computer or phone and send a friend the code or link.",
    "Откройте комнату": "Open the room",
    "Введите своё имя и нажмите «Войти в комнату» (при первом запуске разрешите доступ к микрофону и камере).":
      "Enter your name and press “Enter the room” (allow microphone and camera access on the first run).",
    "Пригласите друга": "Invite a friend",
    "Нажмите «Скопировать код комнаты» (или «Скопировать ссылку») и отправьте другу в любом мессенджере.":
      "Press “Copy room code” (or “Copy link”) and send it to your friend in any messenger.",
    "Друг подключается": "Your friend joins",
    "Что нужно для работы": "What you need",
    "Стабильный интернет или общий домашний Wi-Fi.": "Stable internet or a shared home Wi-Fi.",
    "Если не подключается": "If the connection fails",
    "Перезагрузите домашний роутер:": "Reboot the home router:",
    "Создатель комнаты должен держать программу открытой — пока он в комнате, комната работает.":
      "The room creator must keep the program open — the room works while they are in it.",
    "Понятно": "Got it",
    "Виртуальная LAN для игр": "Virtual LAN for games",
    "не найден": "not found",
    "UDP-мост для игр:": "UDP bridge for games:",
    "не запущен": "not running",
    "Указать wireguard.exe вручную": "Locate wireguard.exe manually",
    "Забаненных участников нет.": "No banned participants.",
    "Игровой зал": "Game hall",
    "Столы для девяти настольных игр": "Tables for nine board games",
    "Звук игр": "Game sound",
    "Выбор игры": "Game selection",
    "9 настольных игр": "9 board games",
    "Столы": "Tables",
    "Стол": "Table",
    "Журнал партии": "Match log",
    "Сообщение… Enter": "Message… Enter",
    "Отправить": "Send",
    "Свернуть игру в мини-окно": "Minimize the game to a mini window",
    "В окно": "In a window",
    "Открыть партию в отдельном окне поверх всех окон":
      "Open the game in a separate always-on-top window",
    "Партия открыта в отдельном окне": "The game is open in a separate window",
    "Открыть игровой зал в отдельном окне поверх всех окон":
      "Open the game hall in a separate always-on-top window",
    "Игровой зал открыт в отдельном окне": "The game hall is open in a separate window",
    "Окно партии": "Game window",
    "Потяните, чтобы переместить окно": "Drag to move the window",
    "Свернуть окно": "Minimize window",
    "Закрыть окно": "Close window",
    "Потяните за угол, чтобы изменить размер окна": "Drag the corner to resize the window",
    "В зал": "To the hall",
    "Стол закрыт — закройте окно": "The table is closed — close the window",
    "Мини-окно игры": "Game mini window",
    "Мини-окно игры: нажмите, чтобы открыть зал": "Game mini window: press to open the hall",
    "Развернуть": "Restore",
    "Твой ход": "Your turn",
    "Ход соперника": "Opponent's turn",
    "Ждём соперника": "Waiting for the opponent",
    // ---------- игровой зал и чат ----------
    "Выберите игру и создайте стол — свободные места займут боты.":
      "Pick a game and create a table — bots take the free seats.",
    "Отпустите файлы — отправлю в чат": "Drop the files — they will go to the chat",
    "До 5 файлов, до 512 МБ каждый (в окне программы без предела)":
      "Up to 5 files, up to 512 MB each (no limit in the desktop app)",
    "Доступ к камере и микрофону": "Camera and microphone access",
    "Повторить": "Retry",
    "Продолжить без устройств": "Continue without devices",
    "Участник": "Participant",
    "Правила игры": "Game rules",
    "Закрыть (Esc)": "Close (Esc)",
    "Версия приложения": "App version",
    "Открыть порты заново и проверить их снаружи": "Re-open the ports and check them from the outside",
    "Проверить автопроброс и скопировать отчёт для поддержки":
      "Check port forwarding and copy a report for support",
    "Гостю нужна ссылка с адресом этого компьютера — он предупредит об этом":
      "A guest needs a link with this computer's address — they will be warned about it",
    "Пригласить человека по ссылке": "Invite someone by link",
    "Автопроброс портов через UPnP": "Automatic port forwarding via UPnP",
    "Режим экономии: выключить камеру и анимации, чтобы не тормозила игра":
      "Save mode: turn off the camera and animations so the game runs smoothly",
    "Забаненные участники": "Banned participants",
    "Создатель комнаты": "Room creator",
    "Скопировать виртуальный IP": "Copy the virtual IP",
    "Развернуть на весь экран": "Expand to full screen",
    "На весь экран (F)": "Full screen (F)",
    "Свернуть кинозал (Esc)": "Collapse the cinema hall (Esc)",
    "Остановить фильм у всех участников комнаты": "Stop the movie for every room member",
    "Микрофон (M)": "Microphone (M)",
    "Устройство микрофона": "Microphone device",
    "Переключить микрофон": "Switch the microphone",
    "Камера (V)": "Camera (V)",
    "Шумоподавление (N)": "Noise suppression (N)",
    "Устройство камеры": "Camera device",
    "Переключить камеру": "Switch the camera",
    "Демонстрация экрана (S)": "Screen sharing (S)",
    "Чат и файлы (C)": "Chat and files (C)",
    "Игровой зал (G)": "Game hall (G)",
    "Кинозал (K)": "Cinema hall (K)",
    "Виртуальная LAN (для игр по сети)": "Virtual LAN (for network games)",
    "Завершить звонок": "End the call",
    // Звук звонка в оболочке Android: кнопка «Динамик / У уха».
    "Динамик": "Speaker",
    "Наушники": "Headset",
    "У уха": "At ear",
    "Звук звонка: основной динамик": "Call sound: main speaker",
    "Звук звонка: разговорный динамик": "Call sound: earpiece",
    "Звук звонка: наушники": "Call sound: headset",
    "Звук: основной динамик": "Sound: main speaker",
    "Звук: разговорный динамик": "Sound: earpiece",
    "Звук: наушники": "Sound: headset",
    "Переключение звука доступно в приложении GarnyDS":
      "Sound switching is available in the GarnyDS app",
    "Звук уведомлений о новых участниках включён": "New-participant notification sound is on",
    "Скрыть чат": "Hide the chat",
    "Прикрепить файл": "Attach a file",
    "Звуки игр включены (нажмите, чтобы выключить)": "Game sounds are on (click to turn off)",
    "Свернуть (Esc)": "Collapse (Esc)",
    "Как вас называть": "What to call you",
    "Пусто — вход свободный": "Empty — free entry",
    "stun:сервер:порт": "stun:server:port",
    "15 или 31 символ": "15 or 31 characters",
    "Если хост задал пароль": "If the host set a password",
    "Гайд: как создать комнату и подключиться": "Guide: how to create a room and join",
    "Громкость фильма": "Movie volume",
    "Текстовый чат комнаты": "Room text chat",
    "Закрыть гайд": "Close the guide",
    "Список игр и столов": "List of games and tables",
    "Действия с сообщением": "Message actions",
    "Действия с полем ввода": "Input field actions",
    "Ссылка на видео: YouTube, Rutube, VK или прямой .mp4/.m3u8":
      "Video link: YouTube, Rutube, VK or a direct .mp4/.m3u8",
    // ---------- голос, камера, шумодав ----------
    "Гость": "Guest",
    "Базовое шумоподавление (N)": "Basic noise suppression (N)",
    "Умный шумодав RNNoise (N)": "Smart RNNoise noise gate (N)",
    "Шумодав+": "Noise gate+",
    "Тема: ": "Theme: ",
    "Тема": "Theme",
    " (нажмите, чтобы сменить)": " (click to change)",
    "светлая": "light",
    "тёмная": "dark",
    "Язык интерфейса": "Interface language",
    "нажмите, чтобы сменить": "click to change",
    "Язык": "Language",
    "Медведь": "Bear",
    "Лис": "Fox",
    "Сова": "Owl",
    "Волк": "Wolf",
    "Кот": "Cat",
    "Енот": "Raccoon",
    "Ворон": "Raven",
    "Рысь": "Lynx",
    "Б": "B",
    "КБ": "KB",
    "МБ": "MB",
    "ГБ": "GB",
    "ТБ": "TB",
    "Скопировано": "Copied",
    "Ваше имя в комнате:": "Your name in the room:",
    "сеть": "network",
    "Интернет (внешний IP через UPnP)": "Internet (external IP via UPnP)",
    "Нет доступных адресов": "No available addresses",
    "Локальный сервер недоступен": "The local server is unavailable",
    "Не удалось получить список адресов": "Could not get the address list",
    "Локальный сервер запущен": "The local server is running",
    "Версия приложения недоступна": "App version is unavailable",
    "версия недоступна": "version unavailable",
    "Проверяю UPnP…": "Checking UPnP…",
    "адрес": "address",
    "порт открыт": "port open",
    "серый IP": "grey IP",
    "локальная сеть": "local network",
    "Проверяю IP: роутер (UPnP) и STUN…": "Checking the IP: router (UPnP) and STUN…",
    "UPnP: перезагрузите роутер": "UPnP: reboot the router",
    "UPnP: порт открыт": "UPnP: port open",
    "UPnP: серый IP": "UPnP: grey IP",
    "UPnP: вирт. сеть": "UPnP: virt. network",
    "нет связи с сервером": "no connection to the server",
    "нет": "no",
    "неизвестный сервис": "unknown service",
    "работает": "works",
    "не удался": "failed",
    "нужна проверка": "needs a check",
    "Проверяю…": "Checking…",
    "Диагностика завершена": "Diagnostics finished",
    "Проброс портов выполнен": "Port forwarding is done",
    "Список пуст — используется базовый пул серверов.":
      "The list is empty — the base server pool is used.",
    "Список сохранён в браузере, но локальный сервер недоступен — повторим при следующем запуске.":
      "The list is saved in the browser, but the local server is unavailable — we will retry on the next start.",
    "Список сохранён: используется при определении IP и в iceServers.":
      "The list is saved: it is used for IP detection and in iceServers.",
    "Неверный адрес — пример: stun:stun.example.com:3478":
      "Invalid address — example: stun:stun.example.com:3478",
    "Введите STUN-сервер в формате stun:сервер:порт":
      "Enter a STUN server as stun:server:port",
    "Этот STUN-сервер уже добавлен": "This STUN server is already added",
    "STUN-сервер удалён": "STUN server removed",
    "Возвращён базовый пул серверов.": "The base server pool is back.",
    "Список STUN-серверов сброшен по умолчанию": "The STUN server list was reset to defaults",
    "Скопировать ссылку (IPv4, для входа через браузер)":
      "Copy link (IPv4, to join from a browser)",
    "Адрес комнаты не определён — проверьте сетевые интерфейсы":
      "The room address is not detected — check the network interfaces",
    "Отправляйте ссылку только тем, кому доверяете: адрес увидят все, кто её откроет.":
      "Send the link only to people you trust: anyone who opens it sees the address.",
    "Ссылка ещё не готова — проверьте сетевые интерфейсы":
      "The link is not ready yet — check the network interfaces",
    "Ссылка с вашим IP-адресом скопирована": "The link with your IP address was copied",
    "Не удалось скопировать ссылку": "Could not copy the link",
    "Адрес комнаты не определён": "The room address is not detected",
    "Не удалось скопировать ссылку — выделите её вручную":
      "Could not copy the link — select it manually",
    "Код комнаты ещё не готов — повторите через секунду":
      "The room code is not ready yet — try again in a second",
    "Код комнаты не распознан — проверьте, что скопировали его целиком":
      "The room code was not recognised — make sure you copied all of it",
    "Код распознан — нажмите «Подключиться».": "Code recognised — press “Join”.",
    "Разрешите всплывающие окна или скопируйте ссылку вручную":
      "Allow pop-up windows or copy the link manually",
    "Введите свой никнейм — его увидят участники комнаты.":
      "Enter your nickname — room members will see it.",
    "Комната: подключение по ссылке": "Room: joining by link",
    "Вас пригласили в комнату — нажмите «Подключиться».":
      "You were invited to a room — press “Join”.",
    "Приглашение принято — нажмите «Подключиться»": "Invitation accepted — press “Join”",
    "Камера не найдена": "No camera found",
    "выбран": "selected",
    "Микрофон не найден": "No microphone found",
    "Доступен один микрофон": "Only one microphone is available",
    "Шумодав + включён автоматически": "Noise gate + turned on automatically",
    "Умный шумодав недоступен — включено базовое шумоподавление":
      "The smart noise gate is unavailable — basic noise suppression is on",
    "Доступ к микрофону": "Microphone access",
    "Выключить микрофон (M)": "Turn the microphone off (M)",
    "Включить микрофон (M)": "Turn the microphone on (M)",
    "Вкл. микро": "Mic on",
    "Вкл. камеру": "Camera on",
    "Микрофон включён": "Microphone is on",
    "Микрофон выключен": "Microphone is off",
    "идёт демонстрация экрана": "screen sharing is on",
    "камера включена": "camera is on",
    "камера выключена": "camera is off",
    "Микрофон недоступен": "Microphone is unavailable",
    "Сначала остановите демонстрацию экрана": "Stop screen sharing first",
    "Камера недоступна": "Camera is unavailable",
    "Не удалось получить доступ к камере": "Could not access the camera",
    "Камера включена": "Camera is on",
    "Не удалось переключить камеру": "Could not switch the camera",
    "Камера переключена": "Camera switched",
    "Доступна одна камера": "Only one camera is available",
    "Камера: задняя": "Camera: rear",
    "Камера: фронтальная": "Camera: front",
    "Звук уведомлений о новых участниках включён (нажмите, чтобы выключить)":
      "New-participant sound is on (click to turn off)",
    "Звук уведомлений выключен (нажмите, чтобы включить)":
      "Notification sound is off (click to turn on)",
    "Звук уведомлений выключен": "Notification sound is off",
    "Звук уведомлений включён": "Notification sound is on",
    "Звуки игр выключены (нажмите, чтобы включить)": "Game sounds are off (click to turn on)",
    "Звуки игр выключены": "Game sounds are off",
    "Звуки игр включены": "Game sounds are on",
    "RNNoise не загрузился вовремя": "RNNoise did not load in time",
    "RNNoise недоступен": "RNNoise is unavailable",
    "AudioContext недоступен": "AudioContext is unavailable",
    "Нет выходной аудиодорожки": "No output audio track",
    "getUserMedia недоступен": "getUserMedia is unavailable",
    "Нет аудиодорожки": "No audio track",
    "Не удалось применить шумодав к соединению": "Could not apply the noise gate to the connection",
    "Не удалось переключить шумоподавление": "Could not toggle noise suppression",
    "Шумодав: ": "Noise gate: ",
    "Включить звук участника": "Unmute the participant",
    "Отключить звук участника (только у вас)": "Mute the participant (only for you)",
    "Кикнуть участника из комнаты": "Kick the participant from the room",
    "Забанить IP участника на 24 часа": "Ban the participant's IP for 24 hours",
    "Не удалось скопировать IP": "Could not copy the IP",
    "Подключение…": "Connecting…",
    "Демонстрация экрана": "Screen sharing",
    "Камера выключена": "Camera is off",
    "В комнате": "In the room",
    "—мс": "—ms",
    "Пинг до участника недоступен": "Participant ping is unavailable",
    "участник": "participant",
    "Нет связи с комнатой — команда не отправлена":
      "No connection to the room — the command was not sent",
    "Не удалось подключиться к комнате": "Could not connect to the room",
    "Подключение к комнате…": "Connecting to the room…",
    "Комната заполнена": "The room is full",
    "Неверный пароль комнаты": "Wrong room password",
    "Подключения с вашего IP временно заблокированы": "Connections from your IP are temporarily blocked",
    "Комната закрыла соединение": "The room closed the connection",
    "Соединение с комнатой потеряно": "The connection to the room was lost",
    "соединение с комнатой закрыто": "the connection to the room is closed",
    "ошибка": "error",
    "Комната защищена паролем — нужен пароль для чтения чата":
      "The room is password-protected — a password is needed to read the chat",
    "Видео": "Video",
    "видео": "video",
    "Хост забанил вас в комнате": "The host banned you from the room",
    "Вас удалили из комнаты": "You were removed from the room",
    "Не удалось согласовать соединение с участником":
      "Could not negotiate a connection with the participant",
    "Остановить демонстрацию экрана (S)": "Stop screen sharing (S)",
    "Стоп экран": "Stop screen",
    "неизвестная ошибка": "unknown error",
    "устройство не найдено": "device not found",
    "устройство занято другим приложением": "the device is busy with another application",
    "неподдерживаемое разрешение": "unsupported resolution",
    "Не удалось захватить экран": "Could not capture the screen",
    "Демонстрация экрана недоступна в этом окне": "Screen sharing is unavailable in this window",
    "Демонстрация экрана отменена": "Screen sharing cancelled",
    "Не удалось захватить экран: ": "Could not capture the screen: ",
    "Демонстрация экрана со звуком запущена": "Screen sharing with sound started",
    "Демонстрация экрана остановлена": "Screen sharing stopped",
    // ---------- кинозал ----------
    "Видео этого участника пока недоступно": "This participant's video is not available yet",
    "Обычный размер": "Normal size",
    "Вернуть окно (F)": "Restore the window (F)",
    "Полноэкранный режим недоступен": "Full-screen mode is unavailable",
    "Видео по ссылке": "Video by link",
    "VK Видео": "VK Video",
    "Браузер не воспроизводит этот формат (MKV/HEVC/AVI): ":
      "The browser cannot play this format (MKV/HEVC/AVI): ",
    "выберите файл MP4 (H.264).": "choose an MP4 (H.264) file.",
    "Файл не читается: возможно, он повреждён или ещё копируется.":
      "The file cannot be read: it may be damaged or still copying.",
    "Ошибка декодирования видео: нужен MP4 (H.264).":
      "Video decoding error: an MP4 (H.264) file is required.",
    "Не удалось загрузить видео: проверьте прямую ссылку и доступность потока.":
      "Could not load the video: check the direct link and that the stream is reachable.",
    "адрес hls.js не задан": "the hls.js address is not set",
    "hls.js не инициализировался": "hls.js did not initialise",
    "hls.js не загрузился": "hls.js did not load",
    "Хост ещё не включил фильм — ждите начала показа.":
      "The host has not started the movie yet — wait for the show to begin.",
    "Выйти из просмотра (фильм останется у остальных)":
      "Leave the viewing (the movie keeps playing for the others)",
    "Завершить для всех": "Stop for everyone",
    "Выйти из просмотра": "Leave the viewing",
    "Каталог": "Catalog",
    "Онлайн-каталог фильмов: Rutube, VK Видео, HDVB, Kodik":
      "Online movie catalog: Rutube, VK Video, HDVB, Kodik",
    "Поиск фильма по названию: Rutube, VK Видео, HDVB, Kodik":
      "Search movies by title: Rutube, VK Video, HDVB, Kodik",
    "Найти": "Find",
    "Скрыть": "Hide",
    "Скрыть каталог": "Hide the catalog",
    "Все источники": "All sources",
    "Популярное": "Popular",
    "Новинки": "New",
    "Все": "All",
    "Все годы": "All years",
    "Все жанры": "All genres",
    "Год": "Year",
    "Жанр": "Genre",
    "Годы выпуска в витрине": "Release years in the showcase",
    "Жанр в витрине": "Genre in the showcase",
    "2020-е": "2020s",
    "2010-е": "2010s",
    "2000-е": "2000s",
    "90-е": "1990s",
    "80-е": "1980s",
    "Фильмы": "Movies",
    "Сериалы": "Series",
    "Мультфильмы": "Cartoons",
    "Мультфильм": "Cartoon",
    "Аниме": "Anime",
    "Боевик": "Action",
    "Комедия": "Comedy",
    "Драма": "Drama",
    "Фэнтези": "Fantasy",
    "Фантастика": "Sci-Fi",
    "Триллер": "Thriller",
    "Ужасы": "Horror",
    "Приключения": "Adventure",
    "Детектив": "Detective",
    "Мелодрама": "Melodrama",
    "Загружаю витрину…": "Loading the showcase…",
    "Загружаю…": "Loading…",
    "Показать ещё": "Show more",
    "Ничего не нашлось: попробуйте другие фильтры.":
      "Nothing was found: try other filters.",
    "Ищу…": "Searching…",
    "Назад к поиску": "Back to search",
    "Введите название фильма — найдём на Rutube, VK Видео, HDVB и Kodik.":
      "Enter a movie title — we will search Rutube, VK Video, HDVB and Kodik.",
    "Ничего не нашлось: попробуйте другое название.":
      "Nothing was found: try another title.",
    "Введите название фильма (минимум 2 буквы)":
      "Enter a movie title (at least 2 letters)",
    "Источник не отдал ссылку на поток": "The source did not return a stream link",
    "Искать по названию": "Search by title",
    "Источник не отдал этот фильм — ищу по названию":
      "The source did not return this movie — searching by title",
    "Источник не отдал поток — ищу по названию":
      "The source did not return a stream — searching by title",
    "Фильм": "Movie",
    "Сериал": "Series",
    "фильмы, без сериалов": "movies, no series",
    "фильмы и сериалы": "movies and series",
    "фильмы, мультипереводы": "movies, multi-dub",
    "фильмы и сериалы, мультипереводы": "movies and series, multi-dub",
    "Сортировка": "Sort",
    "Порядок фильмов в выдаче": "The order of titles in the results",
    "Сначала свежие": "Newest first",
    "По дате заливки на сайт": "By upload date on the site",
    "По просмотрам на сайте": "By views on the site",
    "По длительности": "By duration",
    "По названию": "By title",
    "Дубляж": "Dubbed",
    "Многоголосый": "Multi-voice",
    "Двухголосый": "Two-voice",
    "Одноголосый": "Single-voice",
    "Оригинал": "Original",
    "Без трейлеров (> 40 мин)": "No trailers (> 40 min)",
    "Скрыть трейлеры и короткие ролики — останутся фильмы и серии длиннее 40 минут":
      "Hide trailers and short clips — only movies and episodes longer than 40 minutes remain",
    "Площадка не отдала прямой поток видео": "The site did not provide a direct video stream",
    "Источник не выбран. Вставьте ссылку или выберите файл с ПК.":
      "No source selected. Paste a link or choose a file from the PC.",
    "Загружаю HLS-плеер…": "Loading the HLS player…",
    "HLS-плеер не загрузился: ": "The HLS player did not load: ",
    "Загружаю HLS-поток…": "Loading the HLS stream…",
    "HLS-поток не открылся: проверьте ссылку и доступность канала.":
      "The HLS stream did not open: check the link and that the channel is reachable.",
    "Звук выключен браузером — поднимите громкость на панели.":
      "The browser muted the sound — raise the volume on the panel.",
    "🔊 Поднимите громкость на панели кинозала": "🔊 Raise the volume on the cinema panel",
    "Нажмите Play, чтобы присоединиться к просмотру.": "Press Play to join the viewing.",
    "Кинозал доступен внутри звонка": "The cinema hall is available during a call",
    "Нужна ссылка вида https://… или файл с ПК": "A https://… link or a file from the PC is required",
    "Просмотр остановлен. Вставьте новую ссылку или выберите файл.":
      "The viewing is stopped. Paste a new link or choose a file.",
    "Управляет ведущий: пауза и перемотка синхронны у всех":
      "The host controls it: pause and seeking are synced for everyone",
    "Просмотр ещё не начат.": "The viewing has not started yet.",
    "Просмотр завершён. Вставьте новую ссылку или выберите файл.":
      "The viewing is finished. Paste a new link or choose a file.",
    "Вы завершили просмотр для всех участников": "You stopped the viewing for everyone",
    "Вы вышли из просмотра. Кинозал вернулся в исходное состояние.":
      "You left the viewing. The cinema hall is back to its initial state.",
    "Вы вышли из просмотра": "You left the viewing",
    "Вы завершили просмотр": "You stopped the viewing",
    "Закрыть фильм": "Close the movie",
    "Фильм включён": "The movie is on",
    "Вставьте ссылку на видео — поток запустится сразу. Пауза и перемотка работают как в обычном плеере.":
      "Paste a video link — the stream starts right away. Pause and seeking work like in a regular player.",
    "Вставьте ссылку на видео или выберите файл с ПК — фильм запустится сразу. Пауза и перемотка работают как в обычном плеере.":
      "Paste a video link or choose a file from the PC — the movie starts right away. Pause and seeking work like in a regular player.",
    "Полноэкранный режим недоступен — кинозал развёрнут внутри окна":
      "Full-screen mode is unavailable — the cinema hall is expanded inside the window",
    "Готовлю файл к раздаче…": "Preparing the file for sharing…",
    "Сервер комнаты не выдал ссылку на видео": "The room server did not provide a video link",
    "Локальный файл": "Local file",
    "Выбор файлов недоступен в этом окне": "File selection is unavailable in this window",
    "ведущий": "host",
    "Вставьте ссылку на видео": "Paste a video link",
    "Фильм включён для всех участников комнаты": "The movie is on for every room member",
    "файла": "of the file",
    "файл": "file",
    // ---------- файлы и чат ----------
    " — передано": " — sent",
    "Передано": "Sent",
    "Отправлено": "Sent",
    "Передача прервана": "Transfer interrupted",
    " передано": " sent",
    "Открыть папку загрузок": "Open the downloads folder",
    "Файл отправлен из этого окна и остаётся в его памяти":
      "The file was sent from this window and stays in its memory",
    "Файл готов, но связь с комнатой отсутствует":
      "The file is ready, but there is no connection to the room",
    "Скачать файл": "Download the file",
    "Папка": "Folder",
    "Скачать": "Download",
    "сертификат": "certificate",
    "Этот файл уже лежит в памяти телефона": "This file is already stored on the phone",
    "Этот файл уже лежит на вашем компьютере": "This file is already on your computer",
    "Ссылка на файл недоступна": "The file link is unavailable",
    "Не удалось сохранить файл на телефон": "Could not save the file to the phone",
    "Скачивание отменено": "Download cancelled",
    "Скачивание прервано: проверьте связь с отправителем":
      "Download interrupted: check the connection to the sender",
    "Не удалось сохранить файл: диск недоступен":
      "Could not save the file: the disk is unavailable",
    "Сертификат участника отклонён — файл не скачан, повторите":
      "The participant certificate was rejected — the file was not downloaded, try again",
    "Скачивание открыто в браузере": "The download was opened in the browser",
    "Отправитель недоступен: попросите передать файл заново":
      "The sender is unavailable: ask them to send the file again",
    "Не удалось скачать файл": "Could not download the file",
    "Чат доступен внутри звонка": "The chat is available during a call",
    "Нет связи с комнатой — сообщение осталось локально":
      "No connection to the room — the message stayed local",
    "Не удалось зашифровать сообщение — оно не отправлено":
      "Could not encrypt the message — it was not sent",
    "🔒 Зашифрованное сообщение — введите пароль комнаты, чтобы прочитать":
      "🔒 Encrypted message — enter the room password to read it",
    "Скрыть чат (C)": "Hide the chat (C)",
    "Показать чат (C)": "Show the chat (C)",
    "Сообщение скопировано": "Message copied",
    "Не удалось скопировать сообщение": "Could not copy the message",
    "Название файла скопировано": "File name copied",
    "Не удалось скопировать название": "Could not copy the name",
    "Ссылка на файл скопирована": "File link copied",
    "Ссылка недоступна": "The link is unavailable",
    "Копировать текст": "Copy the text",
    "Копировать название": "Copy the name",
    "Вставить": "Paste",
    "Копировать": "Copy",
    "Вырезать": "Cut",
    "Очистить": "Clear",
    "Не удалось прочитать буфер обмена — нажмите Ctrl+V":
      "Could not read the clipboard — press Ctrl+V",
    "Нечего копировать": "Nothing to copy",
    "Вырезано": "Cut",
    "Нечего вырезать": "Nothing to cut",
    "Файлами можно делиться внутри звонка": "Files can be shared during a call",
    "Файл отправлен в чат": "The file was sent to the chat",
    "Регистрирую файл…": "Registering the file…",
    "Сервер комнаты не выдал ссылку на файл": "The room server did not provide a file link",
    "загрузка отменена": "upload cancelled",
    "Не удалось получить список банов": "Could not get the ban list",
    "Разбанить": "Unban",
    "Не удалось разбанить IP": "Could not unban the IP",
    // ---------- виртуальная LAN и подключение ----------
    "поймано ": "captured ",
    "отправлено ": "sent ",
    "принято ": "received ",
    "впрыснуто ": "injected ",
    "транзит ": "transit ",
    "ошибок ": "errors ",
    "без адресов ": "without addresses ",
    "дубль-broadcast": "duplicate broadcast",
    "цели: ": "targets: ",
    "цели: нет": "targets: none",
    "режим: ": "mode: ",
    "портов: ": "ports: ",
    "ошибка: ": "error: ",
    "Скопировать ": "Copy ",
    "виртуальная сеть ": "virtual network ",
    "локальная сеть ": "local network ",
    "внешний адрес ": "external address ",
    "Виртуальная LAN включена": "Virtual LAN is on",
    " — нажмите, чтобы выключить": " — click to turn it off",
    "вкл.": "on",
    "LAN: ожидание WireGuard…": "LAN: waiting for WireGuard…",
    "Хост выключил виртуальную LAN": "The host turned the virtual LAN off",
    "Виртуальная LAN отключена": "Virtual LAN is off",
    "Виртуальная LAN включена: ": "Virtual LAN is on: ",
    "подключено": "connected",
    "Виртуальная LAN выключена": "Virtual LAN turned off",
    "Не удалось включить виртуальную LAN": "Could not turn the virtual LAN on",
    "Виртуальная LAN включается во время звонка": "The virtual LAN is turned on during a call",
    "Виртуальная LAN недоступна": "Virtual LAN is unavailable",
    "Подключение виртуальной сети (ожидание WireGuard)…":
      "Connecting the virtual network (waiting for WireGuard)…",
    "Сначала включите виртуальную LAN на компьютере хоста":
      "Turn the virtual LAN on the host computer first",
    "Нет связи с комнатой — повторите позже": "No connection to the room — try again later",
    "Ошибка виртуальной LAN": "Virtual LAN error",
    "Хост не выдал конфиг виртуальной LAN": "The host did not provide the virtual LAN config",
    "wireguard.exe выбран — включаю виртуальную LAN":
      "wireguard.exe selected — turning the virtual LAN on",
    "Нельзя подключиться к собственному адресу": "You cannot connect to your own address",
    "Сервер комнаты недоступен: пароль не сохранён":
      "The room server is unavailable: the password was not saved",
    "GarnyDS — Голосовой звонок": "GarnyDS — Voice call",
    "Микрофон восстановлен после сворачивания":
      "The microphone was restored after minimising the window",
    "Микрофон отключился — включите его заново": "The microphone stopped — turn it on again",
    "Введите код комнаты": "Enter the room code",
    "Введите код комнаты (15 символов) от хоста.":
      "Enter the room code (15 characters) from the host.",
    "Не удалось подключиться": "Could not connect",
    "Звонок завершён": "The call ended",
    "Нажмите, чтобы изменить имя": "Click to change the name",
    "Выйти из комнаты?": "Leave the room?",
    "Имя видят остальные участники комнаты.": "Other room members see the name.",
    "Лёгкий": "Easy",
    "Средний": "Medium",
    "Сложный": "Hard",
    "красный": "red",
    "жёлтый": "yellow",
    "зелёный": "green",
    "синий": "blue",
    "пропуск": "skip",
    "заворот": "reverse",
    "заказ цвета": "colour order",
    "Сервер не отвечает (": "The server is not responding (",
    " с)": " s)",
    "Неверные данные": "Invalid data",
    "Дождитесь ответа на предыдущее действие": "Wait for the previous action to complete",
    "Ошибка игрового запроса": "Game request error",
    // ---------- игры ----------
    "Крестики-нолики": "Tic-tac-toe",
    "3×3 · соберите три своих знака в ряд": "3×3 · line up three of your marks",
    "Шахматы": "Chess",
    "классические правила · мат и пат": "classic rules · checkmate and stalemate",
    "Шашки": "Checkers",
    "взятие обязательно · дамки бьют в любую сторону":
      "capturing is mandatory · kings move in any direction",
    "Нарды": "Backgammon",
    "длинные и короткие · два кубика · сброс в дом": "long and short · two dice · bear off home",
    "Морской бой": "Battleship",
    "10×10 · расстановка и выстрелы": "10×10 · deployment and shots",
    "Дурак": "Durak",
    "36 или 52 карты · козырь под колодой · 2–6 мест":
      "36 or 52 cards · trump under the deck · 2–6 seats",
    "Цветосброс": "Colour Shed",
    "108 карт · 2–8 игроков · цвет или значение · крик «Последняя!»":
      "108 cards · 2–8 players · colour or value · shout “Last one!”",
    "Козёл": "Kozel",
    "54 карты · джокеры · сменный козырь · штрафы до 12":
      "54 cards · jokers · changing trump · penalties up to 12",
    "Покер": "Poker",
    "холдем · омаха · 5-card draw · 2–8 мест · блайнды 10/20 · стек 1000":
      "hold'em · omaha · 5-card draw · 2–8 seats · blinds 10/20 · stack 1000",
    "Для этой игры правила пока не добавлены": "Rules for this game are not added yet",
    "Игра": "Game",
    "Комнаты нет — доступны игры с ботами": "No room — games with bots are available",
    "Столов: ": "Tables: ",
    "Игры недоступны: ": "Games are unavailable: ",
    "Список столов недоступен: ": "The table list is unavailable: ",
    " настольных игр": " board games",
    "каталог недоступен": "the catalogue is unavailable",
    " · люди ": " · people ",
    " · боты ": " · bots ",
    "идёт": "live",
    "набор": "open",
    "Стол не найден": "Table not found",
    "Стол недоступен: ": "Table unavailable: ",
    "место ": "seat ",
    "партия идёт": "game in progress",
    "набор игроков": "collecting players",
    "вы наблюдаете": "you are spectating",
    "вы за местом ": "you take seat ",
    "Козырь сменился: ": "Trump changed: ",
    "свободное место": "free seat",
    "бот ждёт старта": "the bot waits for the start",
    "готов к партии": "ready to play",
    "партия окончена": "the game is over",
    "пас": "pass",
    "выбыл": "out",
    "вышел": "left",
    "ходит": "to move",
    "в игре": "in play",
    "без карт": "no cards",
    "готов играть": "ready to play",
    "ждём старта": "waiting for the start",
    "Свободно": "Free",
    "Ошибка: ": "Error: ",
    "Итог: ": "Result: ",
    "банк ": "pot ",
    "Расстановка флота: ": "Fleet deployment: ",
    "козырь ": "trump ",
    " · раунд ": " · round ",
    " · в колоде ": " · in the deck ",
    " · глазки ": " · penalty points ",
    " до ": " up to ",
    "ход: ": "move: ",
    "Ход: ": "Move: ",
    "ваш ход": "your move",
    "кубики: ": "dice: ",
    "Свободных мест: ": "Free seats: ",
    "Все места заняты": "All seats are taken",
    "Дж": "J",
    "ноликами": "with noughts",
    "крестиками": "with crosses",
    " · счёт по победам ": " · score by wins ",
    ", ничьи ": ", draws ",
    " простых, ": " simple, ",
    " дамок · чёрные: ": " kings · black: ",
    " дамок": " kings",
    " · взятие обязательно": " · capturing is mandatory",
    "белыми": "white",
    "чёрными": "black",
    " · ход №": " · move #",
    " · шах!": " · check!",
    " · взято у вас: ": " · captured from you: ",
    "длинные": "long",
    "короткие": "short",
    "Выберите шашку, затем подсвеченный пункт.": "Select a checker, then the highlighted point.",
    "Ждём соперника.": "Waiting for the opponent.",
    " · бар ": " · bar ",
    "Все корабли расставлены — нажмите «Готово»": "All ships are placed — press “Ready”",
    "Корабль не помещается — поверните его": "The ship does not fit — rotate it",
    "Здесь нельзя: мешают другие корабли": "Not allowed here: other ships are in the way",
    "осталось: ": "remaining: ",
    "все корабли на поле": "all ships are on the board",
    "Ваш флот": "Your fleet",
    " · направление: ": " · direction: ",
    "горизонтально": "horizontal",
    "вертикально": "vertical",
    " · соперник ": " · opponent ",
    "готов": "ready",
    "расставляет": "deploying",
    "Ваше поле": "Your board",
    "Поле соперника": "Opponent's board",
    " · у соперника: ": " · the opponent has: ",
    " · потоплено у него: ": " · sunk by you: ",
    "следующего игрока": "the next player",
    "Ждём хода: ": "Waiting for the move of: ",
    "Подкиньте карту того же достоинства или нажмите «Бито».":
      "Throw in a card of the same rank or press “Bito”.",
    "Ваш ход: выберите карту для атаки.": "Your move: choose a card to attack.",
    "Отбивайтесь: выберите карту или нажмите «Взять».":
      "Defend: choose a card or press “Take”.",
    " Можно перевести на ": " You can pass it on to ",
    " — нажмите «Перевод».": " — press “Pass on”.",
    " Перевод недоступен: ": " Passing on is unavailable: ",
    "переводной": "passing",
    "подкидной": "throw-in",
    " · в отбое до ": " · beat up to ",
    "любой": "any",
    "Колода": "Deck",
    "Взять карту": "Take a card",
    "против часовой": "counter-clockwise",
    "по часовой": "clockwise",
    " · Последняя!": " · Last one!",
    "Вы добрали карту — сыграйте её или пропустите ход":
      "You drew a card — play it or skip the turn",
    "Играйте карту того же цвета или значения": "Play a card of the same colour or value",
    " · скорее кричите «Последняя!»": " · shout “Last one!” quickly",
    "Открытая карта": "Open card",
    "Колода пуста": "The deck is empty",
    "козырь-цвет": "trump colour",
    " очк. · ": " pts · ",
    " карт · глазки ": " cards · penalty points ",
    " · перевод": " · passing",
    "Стол пуст — ждём захода": "The table is empty — waiting for the lead",
    "Стол пуст": "The table is empty",
    "Партия завершена.": "The game is over.",
    "Выберите карту.": "Choose a card.",
    " · взятка ": " · trick ",
    "Победа": "Victory",
    "Поражение": "Defeat",
    "Партия завершена": "The game is over",
    "У соперников закончились фишки.": "The opponents are out of chips.",
    "Закончились фишки — вы выбыли из партии.": "You are out of chips — you left the game.",
    "Раздач": "Hands",
    "Наибольший банк": "Biggest pot",
    "Мест осталось": "Seats left",
    " из ": " of ",
    "Ваш стек": "Your stack",
    " фишек": " chips",
    "Выбрано карт: ": "Selected cards: ",
    " — нажмите «Обменять».": " — press “Exchange”.",
    "Кликните карты, которые нужно заменить, и нажмите «Обменять».":
      "Click the cards to replace and press “Exchange”.",
    "Ваш ход: банк ": "Your move: pot ",
    ", до колла ": ", to call ",
    ", минимальный рейз ": ", minimum raise ",
    ", максимум ": ", maximum ",
    "Идёт торговля.": "Betting is in progress.",
    "Вы выбыли: закончились фишки. Партия идёт без вас.":
      "You are out of chips. The game goes on without you.",
    "Ждём соперников.": "Waiting for the opponents.",
    "Введите сумму ставки": "Enter the bet amount",
    "Нужно целое число фишек": "A whole number of chips is required",
    "Минимальный рейз — ": "Minimum raise — ",
    "Максимум — ": "Maximum — ",
    "Флот готов, ждём соперника.": "The fleet is ready, waiting for the opponent.",
    "Кликните по своей сетке, чтобы поставить корабль.":
      "Click your grid to place a ship.",
    "Перевести на ": "Pass on to ",
    "Перевод недоступен": "Passing on is unavailable",
    "Перевод: вкл": "Passing: on",
    "Перевод: выкл": "Passing: off",
    "Перевод": "Pass on",
    "Выберите фигуру, затем клетку назначения.":
      "Choose a piece, then the destination square.",
    "Выберите шашку, затем клетку назначения.": "Choose a checker, then the destination square.",
    "Кликните по пустой клетке.": "Click an empty square.",
    "Ждём хода соперника.": "Waiting for the opponent's move.",
    "Кликните карту для хода.": "Click a card to move.",
    "Сначала выберите игру": "Choose a game first",
    "Сначала выберите шашку": "Choose a checker first",
    "Расставьте весь флот": "Deploy the whole fleet",
    "Экономия: ": "Save mode: ",
    "вручную": "manual",
    "игра": "game",
    "Обычный режим: камера и эффекты снова доступны":
      "Normal mode: the camera and effects are back",
    "Режим экономии выключен": "Save mode is off",
    "Режим экономии: камера, анимации и метраж выключены":
      "Save mode: camera, animations and bitrate are off",
    "Не удалось инициализировать приложение": "Could not initialise the app",
    // ---------- серверные отказы ----------
    "Хост забанил вас в этой комнате": "The host banned you from this room",
    "В комнате уже {n} участников — попробуйте позже":
      "There are already {n} participants in the room — try again later",
    "Комната заполнена ({n} участников)": "The room is full ({n} participants)",
    // ---------- приглашение, сеть, IP ----------
    "Пригласить в комнату": "Invite to the room",
    "Отправьте код комнаты (15 или 31 символ) — гость вставит его в поле «Код комнаты» в приложении GarnyDS. Адрес и порт в приглашении не передаются: они восстанавливаются из кода.":
      "Send the room code (15 or 31 characters) — the guest pastes it into the “Room code” field in GarnyDS. The address and port are not passed in the invitation: they are restored from the code.",
    "Ссылка для входа через браузер содержит ваш IP-адрес. Любой, кому вы её отправите, увидит этот адрес — и в сообщении, и в адресной строке браузера. Безопасный способ пригласить человека — отправить код комнаты: адрес в нём замаскирован и не показывается.":
      "The browser invitation link contains your IP address. Anyone you send it to will see that address — both in the message and in the browser address bar. The safe way to invite someone is to send the room code: the address in it is masked and never shown.",
    "Друг открывает GarnyDS, вводит своё имя, вставляет ваш код и нажимает «Подключиться». Если друг на компьютере — он может просто открыть вашу ссылку в обычном браузере без установки программы.":
      "Your friend opens GarnyDS, enters a name, pastes your code and presses “Join”. If the friend is on a computer, they can simply open your link in a regular browser without installing anything.",
    "Для создания комнаты нужен домашний интернет с прямым («белым») IP или включённый IPv6 (на мобильном интернете 4G создавать комнату обычно не даёт сам оператор, но подключаться к чужой комнате с телефона можно без проблем).":
      "Creating a room needs a home connection with a direct (“white”) IP or IPv6 enabled (on 4G mobile internet the carrier usually does not allow hosting, but joining someone else's room from a phone works fine).",
    "Пароль комнаты — по желанию (если оставить пустым, вход свободный; с паролем включается защита переписки).":
      "The room password is optional (leave it empty for free entry; with a password the chat is protected).",
    "Если друг открыл ссылку в браузере и увидел предупреждение о сертификате — нажмите «Дополнительно → Перейти на сайт» (это локальное прямое соединение без внешнего сервера).":
      "If your friend opened the link in a browser and saw a certificate warning — press “Advanced → Proceed to site” (this is a local direct connection without an external server).",
    "Для виртуальной локальной сети нужен официальный клиент WireGuard для Windows: GarnyDS сам запускает его скрыто и поднимает сетевой адаптер. Установите клиент или укажите путь к wireguard.exe вручную, после чего нажмите переключатель заново.":
      "The virtual LAN needs the official WireGuard client for Windows: GarnyDS starts it hidden and brings the network adapter up. Install the client or set the path to wireguard.exe manually, then press the switch again.",
    "если роутер долго работал без перезагрузки, его таблица портов могла зависнуть — выключите роутер из розетки на 10–15 секунд, включите снова и повторите попытку.":
      "if the router has been running for a long time without a reboot, its port table may have frozen — unplug the router for 10–15 seconds, plug it back in and try again.",
    "Не удалось получить доступ к устройствам. Проверьте, что камера и микрофон не заняты другим приложением, и повторите попытку.":
      "Could not access the devices. Check that the camera and microphone are not busy in another app and try again.",
    "Не удалось получить доступ к микрофону. Проверьте, что его не заняло другое приложение, и повторите попытку.":
      "Could not access the microphone. Check that it is not busy in another app and try again.",
    "IP не определён (UPnP и STUN недоступны) — добавьте рабочий STUN-сервер в настройках ниже или откройте порты 8000–8002 вручную":
      "The IP is not detected (UPnP and STUN are unavailable) — add a working STUN server in the settings below or open ports 8000–8002 manually",
    "Код комнаты (15 символов) присылает хост: адрес и порт в приглашении не передаются, они восстанавливаются из кода. Пароль нужен, только если хост его задал. В браузере подтвердите локальный сертификат.":
      "The host sends the room code (15 characters): the address and port are not passed in the invitation, they are restored from the code. A password is needed only if the host set one. In a browser confirm the local certificate.",
    "используйте любую программу для виртуальной локальной сети (или встроенный режим Виртуальная LAN)":
      "use any virtual LAN program (or the built-in Virtual LAN mode)",
    "Порт автоматически открыт (UPnP) — программы виртуальной сети не требуются":
      "The port is opened automatically (UPnP) — no virtual network programs needed",
    "Порт отвечает отказом — правило проброса на роутере не работает.":
      "The port answers with a refusal — the forwarding rule on the router does not work.",
    "Порт молчит — возможно, роутер без NAT Loopback: проверьте ссылку":
      "The port stays silent — the router may lack NAT Loopback: check the link",
    "с телефона по мобильному интернету.": "from a phone over mobile internet.",
    "Нужно перезагрузить роутер: белый IP есть, но порты не пускают друга":
      "The router needs a reboot: the white IP is there, but the ports do not let your friend in",
    "Внимание: при красном индикаторе создание комнаты из интернета сейчас работать не будет (порт закрыт или серый IP — друг не сможет подключиться)":
      "Careful: with a red indicator hosting from the internet will not work now (the port is closed or the IP is grey — your friend will not be able to connect)",
    "Порт открыт через UPnP — приглашение работает из интернета":
      "The port is open via UPnP — invitations work from the internet",
    "GarnyDS — диагностика автопроброса портов": "GarnyDS — port forwarding diagnostics",
    "Шлюз не найден: SSDP-поиск не дал ответов.": "No gateway found: the SSDP search returned nothing.",
    "Белый IPv4 недоступен — используется прямое подключение по IPv6. Код комнаты и ссылка выданы для IPv6-адреса.":
      "A white IPv4 is unavailable — a direct IPv6 connection is used. The room code and the link are issued for the IPv6 address.",
    "Резервный канал IPv6: работает без UPnP, если у гостя есть IPv6.":
      "Backup IPv6 channel: works without UPnP if the guest has IPv6.",
    "IPv6 не обнаружен: остаётся виртуальная сеть или встроенная Виртуальная LAN.":
      "IPv6 was not detected: a virtual network or the built-in Virtual LAN remains.",
    "Ссылка содержит ваш IP-адрес — отправляйте её только тем, кому доверяете. Код комнаты скрывает адрес.":
      "The link contains your IP address — send it only to people you trust. The room code hides the address.",
    "Код готов, а прямой порт откроется автоматически (UPnP) при создании комнаты.":
      "The code is ready, and the direct port will open automatically (UPnP) when the room is created.",
    "Внешний адрес есть, но порт не открыт (автопроброс не сработал). В домашней сети подключение работает сразу, из интернета — через виртуальную локальную сеть. Если порт не открывается, перезагрузите роутер и повторите проброс.":
      "There is an external address, but the port is not open (automatic forwarding failed). On the home network the connection works right away, from the internet — through a virtual LAN. If the port does not open, reboot the router and retry the forwarding.",
    "Порт открыт на роутере через UPnP — гость подключится из интернета без программ виртуальной сети.":
      "The port is open on the router via UPnP — the guest will connect from the internet without virtual network programs.",
    "Обнаружен сторонний туннель: приглашение и файлы используют физическую сеть. В программе виртуальной сети включите обход локальных сетей (Bypass LAN).":
      "A third-party tunnel was detected: invitations and files use the physical network. In the virtual network program enable LAN bypass (Bypass LAN).",
    "Автопроброс недоступен (UPnP отключён или «серый» IP провайдера) — гость подключается через виртуальную локальную сеть (или встроенный режим Виртуальная LAN).":
      "Automatic forwarding is unavailable (UPnP is off or the carrier IP is “grey”) — the guest connects through a virtual LAN (or the built-in Virtual LAN mode).",
    "Вы открыли ссылку приглашения — адрес комнаты уже известен. Введите свой никнейм и пароль, если хост его задал.":
      "You opened an invitation link — the room address is already known. Enter your nickname and the password if the host set one.",
    "Вы подключены по ссылке приглашения. Ваши имя и пароль сохраняются только на этом устройстве.":
      "You joined through an invitation link. Your name and password are stored on this device only.",
    // ---------- камера, экран, кинозал, файлы ----------
    "Выключить камеру (V) · удерживайте кнопку камеры для переключения между фронтальной и задней":
      "Turn the camera off (V) · hold the camera button to switch between the front and rear camera",
    "Включить камеру (V) · удерживайте кнопку камеры для переключения между фронтальной и задней":
      "Turn the camera on (V) · hold the camera button to switch between the front and rear camera",
    "Системный звук не передаётся: при выборе экрана включите «Поделиться системным звуком»":
      "System sound is not shared: when picking a screen enable “Share system audio”",
    "Демонстрация экрана без звука: выберите «Весь экран» и включите «Показывать системный звук»":
      "Screen sharing without sound: choose “Entire screen” and enable “Share system audio”",
    "Вставьте ссылку на видео или выберите файл с ПК — поток включится у всех участников комнаты. Пауза и перемотка синхронны: управляет тот, кто включил фильм.":
      "Paste a video link or pick a file from the PC — the stream starts for every room member. Pause and seeking are synchronised: the person who started the movie controls them.",
    "Вставьте ссылку на видео — поток включится у всех участников комнаты. Пауза и перемотка синхронны: управляет тот, кто включил фильм.":
      "Paste a video link — the stream starts for every room member. Pause and seeking are synchronised: the person who started the movie controls them.",
    "Перетаскивание файлов больше 512 МБ запрещено — выберите файл через кнопку скрепки в чате":
      "Dragging files larger than 512 MB is not allowed — pick the file with the paperclip button in the chat",
    "Не удалось прочитать перетащенный файл — выберите его через скрепку в чате":
      "Could not read the dropped file — pick it with the paperclip in the chat",
    "Файловый сервер ещё не готов — повторите через секунду":
      "The file server is not ready yet — try again in a second",
    "Файл зарегистрирован, но связь с комнатой отсутствует":
      "The file is registered, but there is no connection to the room",
    "Для работы виртуальной локальной сети установите официальный клиент":
      "For the virtual LAN install the official client",
    "WireGuard для Windows (или укажите путь к wireguard.exe вручную),":
      "WireGuard for Windows (or set the path to wireguard.exe manually),",
    "после чего нажмите переключатель заново.": "then press the switch again.",
    "Это адрес вашего компьютера — подключиться к самому себе нельзя. Проверьте код комнаты.":
      "This is your own computer's address — you cannot connect to yourself. Check the room code.",
    "Неверный пароль комнаты — уточните его у хоста и попробуйте снова.":
      "Wrong room password — ask the host for it and try again.",
    "Перевод включён — кликните подсвеченную карту: ход уйдёт на": "Passing is on — click the highlighted card: the move goes to",
    "Режим экономии включён: камера, анимации и метраж выключены. Нажмите, чтобы вернуть обычный режим.":
      "Save mode is on: camera, animations and bitrate are off. Press to return to the normal mode.",
    "Режим экономии: выключить камеру и анимации, чтобы не тормозила игра.":
      "Save mode: turn off the camera and animations so the game does not lag.",
    "Ставка числом": "Stake as a number",
    "Не удалось восстановить соединение с комнатой":
      "Could not restore the connection to the room",
    "Соединение с комнатой потеряно — переподключаюсь…":
      "The connection to the room was lost — reconnecting…",
    "Создайте комнату": "Create a room",
    "Друг открывает GarnyDS, вводит своё имя, вставляет ваш код и нажимает «Подключиться».":
      "Your friend opens GarnyDS, enters their name, pastes your code and presses “Connect”.",
    "Проверьте, что у обоих есть интернет.": "Check that both of you have internet.",
    // ---------- почта ----------
    "Приглашения по почте": "Email invitations",
    "выкл.": "off",
    "готово": "ready",
    "поиск": "searching",
    "пауза": "paused",
    "истекло": "expired",
    "Приглашения уходят друзьям письмом и принимаются из ящика. Нужен пароль приложения почты — обычный пароль не подойдёт.":
      "Invitations are sent to friends by email and received from the mailbox. An app password is required — a regular password will not work.",
    "Адрес почты": "Email address",
    "Пароль приложения": "App password",
    "Пароль приложения, не пароль почты": "App password, not the mailbox password",
    "Где взять пароль приложения": "Where to get an app password",
    "Искать приглашения в письмах": "Look for invitations in mail",
    "Входить в комнату сразу, без кнопки":
      "Enter the room right away, without a button",
    "Сохранить": "Save",
    "Проверить почту": "Check email",
    "Искать 10 минут": "Search for 10 minutes",
    "🔍 Искать приглашение": "🔍 Find invitation",
    "Остановить поиск": "Stop the search",
    "Почта не настроена.": "Email is not set up.",
    "Список друзей (отправка и приём)": "Friends list (sending and receiving)",
    "Имя": "Name",
    "Приглашения принимаются только от друзей из этого списка. Программа проверяет «Входящие» и «Спам»: если письма нет, откройте «Спам» в почте и нажмите «Не спам».":
      "Invitations are accepted only from friends in this list. The app checks “Inbox” and “Spam”: if the letter is missing, open “Spam” in your mailbox and press “Not spam”.",
    "Получить приглашение по почте": "Get an invitation by email",
    "Пароль приложения для почты": "Email app password",
    "Обычный пароль от почты приложение не принимает: нужен отдельный «пароль приложения». Он создаётся в настройках почты за минуту.":
      "The app does not accept a regular mailbox password: a separate “app password” is needed. It is created in the mail settings in a minute.",
    "Почта → «Все настройки» → «Пароли приложений» → «Создать пароль» → тип «Почтовые программы». Скопируйте выданный пароль.":
      "Mail → “All settings” → “App passwords” → “Create password” → type “Mail programs”. Copy the issued password.",
    "id.mail.ru → «Безопасность» → «Пароли для внешних приложений» → создайте пароль и скопируйте его. Доступ по IMAP включается там же в настройках ящика.":
      "id.mail.ru → “Security” → “Passwords for external apps” → create a password and copy it. IMAP access is enabled there as well, in the mailbox settings.",
    "Аккаунт Google → «Безопасность» → «Двухэтапная аутентификация» → «Пароли приложений» → «Другое (GarnyDS)».":
      "Google account → “Security” → “Two-step verification” → “App passwords” → “Other (GarnyDS)”.",
    "Настройки почты → «Безопасность» → «Пароли для внешних приложений».":
      "Mail settings → “Security” → “Passwords for external apps”.",
    "Пароль приложения хранится только на этом компьютере и зашифрован ключом Windows. В письмах его нет.":
      "The app password is stored only on this computer and is encrypted with the Windows key. It is never in emails.",
    "Приглашение из письма": "Invitation from email",
    "Друг прислал приглашение в комнату.": "A friend sent a room invitation.",
    "Приглашение проверено: программа смотрит «Входящие» и «Спам».":
      "The invitation is checked: the app looks in “Inbox” and “Spam”.",
    "Войти в комнату": "Enter the room",
    "Почта готова: поиск включается кнопкой «Искать приглашение».":
      "Email is ready: start the search with the “Find invitation” button.",
    "Ищем приглашения в письмах…": "Looking for invitations in mail…",
    "Ищем приглашения в письмах… осталось {time}.":
      "Looking for invitations in mail… {time} left.",
    "Поиск приостановлен.": "The search is paused.",
    "Поиск на паузе, сессия истекает через {time}.":
      "The search is paused, the session expires in {time}.",
    "Поиск приостановлен (10 мин истекло).":
      "The search is paused (10 minutes elapsed).",
    "Ошибка почты.": "Email error.",
    "Сервер не принял запрос": "The server rejected the request",
    "Список пуст: принимаются письма только от друзей из списка.":
      "The list is empty: only emails from friends in the list are accepted.",
    "Убрать из списка": "Remove from the list",
    "Убрать {email}": "Remove {email}",
    "Пароль сохранён — введите новый, чтобы заменить":
      "The password is saved — enter a new one to replace it",
    "Введите адрес почты и пароль приложения, затем нажмите «Сохранить».":
      "Enter the email address and the app password, then press “Save”.",
    "Почта недоступна: {error}": "Email is unavailable: {error}",
    "Почта: {error}": "Email: {error}",
    "Почта: вход выполнен": "Email: signed in",
    "Укажите адрес друга": "Enter the friend's address",
    "Этот адрес уже в списке": "This address is already in the list",
    "В списке уже 24 друга": "The list already has 24 friends",
    "Друг добавлен: {email}": "Friend added: {email}",
    "Адрес убран из списка": "The address was removed from the list",
    "Проверяем вход на серверы почты…": "Signing in to the mail servers…",
    "Почта работает: вход на SMTP и IMAP выполнен.":
      "Email works: signed in to SMTP and IMAP.",
    "Включаем поиск приглашений…": "Starting the invitation search…",
    "Ищем приглашения 10 минут": "Looking for invitations for 10 minutes",
    "Поиск приглашений остановлен": "The invitation search is stopped",
    "Настройки почты сохранены": "Email settings saved",
    "Сначала сохраните адрес почты и пароль приложения.":
      "Save the email address and the app password first.",
    "{who} приглашает в комнату.": "{who} invites you to a room.",
    "Друг": "Friend",
    "пароля нет": "no password",
    "Приглашение из письма: подключаемся к комнате":
      "Invitation from email: connecting to the room",
    // ---------- почта: кнопки шапки и комнаты ----------
    "Почта": "Email",
    "Настройки почты": "Email settings",
    "Пригласить по почте": "Invite by email",
    "Друзья": "Friends",
    "Пригласить друзей по почте": "Invite friends by email",
    "Искать приглашение": "Find invitation",
    "Искать приглашение в письмах": "Find an invitation in mail",
    "Идёт поиск приглашений…": "Searching for invitations…",
    "Поиск приглашений… ({time})": "Searching for invitations… ({time})",
    "Ошибка проверки почты (повторить)": "Email check failed (retry)",
    "Идёт поиск приглашений: нажмите, чтобы остановить":
      "Searching for invitations: press to stop",
    "Почта: идёт поиск приглашений": "Email: searching for invitations",
    "Почта: идёт поиск, осталось {time}": "Email: searching, {time} left",
    "Почта: ошибка проверки писем": "Email: mail check failed",
    "Почта: готова к поиску приглашений": "Email: ready to search for invitations",
    "Приглашения отправляет хост комнаты.": "Only the room host sends invitations.",
    "Сначала укажите почту и пароль приложения: кнопка «Почта» в шапке.":
      "Set up the email address and app password first: the “Email” button in the header.",
    "В списке друзей пусто: добавьте адреса в настройках почты.":
      "The friend list is empty: add addresses in the email settings.",
    "Отправка…": "Sending…",
    "Отправлено ✓": "Sent ✓",
    "Повторить": "Retry",
    "Приглашение отправлено: {who}": "Invitation sent: {who}",
    // ---------- гайд и обновление приложения ----------
    "Приглашение можно отправить другу письмом, а можно принимать такие письма от друзей. Нужен «пароль приложения» почты — обычный пароль не подойдёт.":
      "An invitation can be sent to a friend by mail, and letters from friends can be received the same way. A mail “app password” is required — a regular password will not work.",
    "Настройка: кнопка «Почта» в шапке окна → введите адрес почты и пароль приложения → «Сохранить» → «Проверить почту». Там же добавьте друзей в список: письма принимаются только от них.":
      "Setting up: press the “Email” button in the header → enter the email address and the app password → “Save” → “Check email”. Add friends to the list there too: only their letters are accepted.",
    "Отправка: войдите в комнату и нажмите «Друзья» в нижней панели — приглашение с кодом комнаты уйдёт выбранному другу.":
      "Sending: enter the room and press “Friends” in the bottom bar — an invitation with the room code goes to the chosen friend.",
    "Приём: включите «Искать приглашения в письмах», закройте окно и нажмите на главном экране «🔍 Искать приглашение». Программа 10 минут проверяет «Входящие» и «Спам»: письмо от друга из списка открывает комнату сразу. Если нужного письма нет — откройте «Спам» в почте и нажмите «Не спам».":
      "Receiving: turn on “Look for invitations in mail”, close the window and press “🔍 Find invitation” on the home screen. The app checks “Inbox” and “Spam” for 10 minutes: a letter from a friend in the list opens the room right away. If the letter is missing, open “Spam” in your mailbox and press “Not spam”.",
    "Приглашения по почте": "Email invitations",
    "Обновление GarnyDS": "GarnyDS update",
    "Доступно новое обновление": "New update available",
    "Доступно обновление GarnyDS": "GarnyDS update available",
    "Доступно обновление GarnyDS {version}": "GarnyDS {version} update available",
    "Обновление": "Update",
    "Обновить": "Update",
    "Проверить обновления": "Check for updates",
    "Проверить сейчас": "Check now",
    "Текущая версия GarnyDS: {version}.": "Current GarnyDS version: {version}.",
    "Релиз на GitHub ещё не опубликован или у вас последняя версия.":
      "The GitHub release is not published yet or you already have the latest version.",
    "Проверяю новые версии…": "Checking for new versions…",
    "Проверяю обновление…": "Checking for an update…",
    "Проверяю обновление": "Check for an update",
    "Версия {version} — последняя.": "Version {version} is the latest.",
    "Версия {from} → {to}: доступно обновление.":
      "Version {from} → {to}: an update is available.",
    "Скачиваю обновление… {percent}%": "Downloading the update… {percent}%",
    "Обновление скачано — можно устанавливать.":
      "The update is downloaded — you can install it.",
    "Устанавливаю… приложение перезапустится.":
      "Installing… the app will restart.",
    "Ошибка обновления: {error}": "Update error: {error}",
    "Отложить": "Remind later",
    "Позже": "Later",
    "Обновить сейчас": "Update now",
    "Скачать и установить": "Download and install",
    "Скачать APK": "Download APK",
    "Скачать обновление": "Download the update",
    "Страница релизов на GitHub": "Release page on GitHub",
    "Список изменений": "Changelog",
    "Список изменений недоступен.": "The changelog is unavailable.",
    "Обновление доступно только в приложении GarnyDS для Windows.":
      "The update is available only in the GarnyDS app for Windows.",
    "Откройте страницу релизов и скачайте новую версию APK.":
      "Open the release page and download the new APK version.",
    // ---------- кинозал: каталог, варианты и источники ----------
    "Мини-окно": "Picture-in-picture",
    "Обычное окно": "Normal window",
    "Выйти из мини-окна (P)": "Leave picture-in-picture (P)",
    "Картинка в картинке (P)": "Picture in picture (P)",
    "Мини-окно недоступно для этого видео":
      "Picture-in-picture is unavailable for this video",
    "Перемотка фильма": "Movie seeking",
    "Включить звук": "Turn on sound",
    "Звук включён.": "Sound is on.",
    "🔊 Звук включён": "🔊 Sound is on",
    "🔊 Нажмите «Включить звук», чтобы слышать фильм":
      "🔊 Press “Turn on sound” to hear the movie",
    "Звук выключен браузером — нажмите «Включить звук».":
      "The browser muted the sound — press “Turn on sound”.",
    "Сервер перекодирует фильм для браузера (MKV/HEVC/AC-3)…":
      "The server is transcoding the movie for the browser (MKV/HEVC/AC-3)…",
    "Фильм с компьютера может включить только хост комнаты":
      "Only the room host can start a movie from their computer",
    "Фильм с компьютера включает только хост комнаты. Можно вставить ссылку на видео — она включится у всех участников.":
      "Only the room host can start a movie from their computer. You can paste a video link — it will start for every participant.",
    "Выбор фильма": "Movie selection",
    "Озвучка": "Voice",
    "Сезон": "Season",
    "Серия": "Episode",
    "Серии": "Episodes",
    "Плейлист": "Playlist",
    "Качество": "Quality",
    "Звук": "Sound",
    "Звуковая дорожка": "Audio track",
    "Субтитры": "Subtitles",
    "Выкл.": "Off",
    "Звук переключает ведущий": "The host switches the audio track",
    "Субтитры этой дорожки не поддерживаются: нужны текстовые (SRT/ASS)":
      "These subtitles are not supported: text tracks (SRT/ASS) are required",
    "Субтитры включены": "Subtitles on",
    "Субтитры выключены": "Subtitles off",
    "Включить для всех": "Start for everyone",
    "Вернуться в кинозал": "Back to the cinema hall",
    "Закрыть окно и вернуться в кинозал":
      "Close the window and return to the cinema hall",
    "Вернуться к результатам поиска": "Back to search results",
    "Переключать озвучку и качество может ведущий":
      "Only the host can switch the voice track and quality",
    "Введите название фильма — поиск идёт по всем источникам.":
      "Enter a movie title — the search runs across all sources.",
    "История": "History",
    "История поиска и просмотров": "Search and watch history",
    "История поиска": "Search history",
    "История просмотров": "Watch history",
    "Запросов пока нет": "No searches yet",
    "Просмотров пока нет": "Nothing watched yet",
    "Каталог открывается у того, кто создал комнату":
      "The catalog opens for the one who created the room",
    // ---------- кинозал: избранное ----------
    "Избранное": "Favorites",
    "Избранные фильмы: сохраняются в приложении и не пропадают после перезапуска":
      "Favorite movies: kept in the app and survive a restart",
    "В избранное": "Add to favorites",
    "В избранном": "In favorites",
    "Убрать из избранного": "Remove from favorites",
    "В избранном пока пусто": "No favorites yet",
    "Здесь появятся избранные фильмы": "Your favorite movies will appear here",
    "Нажмите на закладку на карточке фильма или в его подробностях — он останется здесь и после перезапуска.":
      "Press the bookmark on a movie card or in its details — the movie stays here even after a restart.",
    // ---------- картинки чата (скриншоты, Ctrl+V) ----------
    "Открыть картинку": "Open image",
    "Просмотр картинки": "Image viewer",
    "Картинка из чата": "Image from chat",
    "Загрузка картинки…": "Loading image…",
    "Картинка недоступна": "Image is no longer available",
    "Картинка уже недоступна": "The image is no longer available",
    "Картинка отправлена в чат": "Image sent to chat",
    "Картинка пустая — нечего отправлять": "The image is empty — nothing to send",
    "В буфере не картинка": "The clipboard does not contain an image",
    "Формат картинки не поддерживается": "This image format is not supported",
    "GIF больше 6 МБ — уменьшите его или пришлите скриншот":
      "The GIF is larger than 6 MB — shrink it or send a screenshot",
    "Не удалось подготовить картинку": "Could not prepare the image",
    "Картинка больше 6 МБ — пришлите картинку поменьше":
      "The image is larger than 6 MB — send a smaller one",
    "Картинками можно делиться внутри звонка":
      "Images can be shared during a call",
    "Нет связи с комнатой — картинка не отправлена":
      "No connection to the room — the image was not sent",
    "Отправляю картинку…": "Sending the image…",
    "Сервер комнаты не принял картинку": "The room server rejected the image",
    "Картинка принята, но связь с комнатой отсутствует":
      "The image was accepted, but the room connection is gone",
    "Картинка хранится только в памяти — на диск ничего не сохраняется.":
      "The image is kept in memory only — nothing is written to disk.",
    "Скачать картинку": "Download the image",
    "Не удалось сохранить картинку на телефон":
      "Could not save the image to the phone",
  };

  // Фразы с подстановками: имя участника, число, название игры.
  // Первый элемент — шаблон поиска, второй — английская замена ($1, $2...).
  const EN_RULES = [
    [/^(.*) подключился\(ась\) к комнате$/, "$1 joined the room"],
    [/^(.*) покинул\(а\) комнату$/, "$1 left the room"],
    [/^(\d+) из (\d+)$/, "$1 of $2"],
    [/^([\d.,]+) Б$/, "$1 B"],
    [/^([\d.,]+) КБ$/, "$1 KB"],
    [/^([\d.,]+) МБ$/, "$1 MB"],
    [/^([\d.,]+) ГБ$/, "$1 GB"],
    [/^([\d.,]+) ТБ$/, "$1 TB"],
    [/^Сервер не отвечает \((\d+) с\)$/, "The server is not responding ($1 s)"],
    [/^Тема: (.*)$/, "Theme: $1"],
    [/^Язык: (.*)$/, "Language: $1"],
    [/^Шумодав: (.*)$/, "Noise gate: $1"],
    [/^Экономия: (.*)$/, "Save mode: $1"],
    [/^Столов: (.*)$/, "Tables: $1"],
    [/^Игроков: (.*)$/, "Players: $1"],
    [/^Свободных мест: (.*)$/, "Free seats: $1"],
    [/^Выбрано карт: (.*)$/, "Selected cards: $1"],
    [/^Мест осталось: (.*)$/, "Seats left: $1"],
    [/^Итог: (.*)$/, "Result: $1"],
    [/^Ошибка: (.*)$/, "Error: $1"],
    [/^Ход: (.*)$/, "Move: $1"],
    [/^Ждём хода: (.*)$/, "Waiting for the move of: $1"],
    [/^Перевести на (.*)$/, "Pass on to $1"],
    [/^Можно перевести на (.*) — нажмите «Перевод»\.$/, "You can pass it on to $1 — press “Pass on”."],
    [/^Козырь сменился: (.*)$/, "Trump changed: $1"],
    [/^Стол недоступен: (.*)$/, "Table unavailable: $1"],
    [/^Игры недоступны: (.*)$/, "Games are unavailable: $1"],
    [/^Список столов недоступен: (.*)$/, "The table list is unavailable: $1"],
    [/^Виртуальная LAN включена: (.*)$/, "Virtual LAN is on: $1"],
    [/^Диагностика автопроброса: проверяю роутер…$/, "Port-forwarding diagnostics: checking the router…"],
    [/^Не удалось захватить экран: (.*)$/, "Could not capture the screen: $1"],
    [/^HLS-плеер не загрузился: (.*)$/, "The HLS player did not load: $1"],
    [/^Браузер не воспроизводит этот формат \(MKV\/HEVC\/AVI\): (.*)$/,
      "The browser cannot play this format (MKV/HEVC/AVI): $1"],
    [/^виртуальная сеть (.+)$/, "virtual network $1"],
    [/^Виртуальная сеть (.+)$/, "Virtual network $1"],
    [/^локальная сеть (.+)$/, "local network $1"],
    [/^Локальная сеть (.+)$/, "Local network $1"],
    // ---------- динамические сообщения ----------
    [/^Версия приложения (.+), доступна (.+) — обновите$/, "App version $1, version $2 is available — update"],
    [/^Версия приложения (.+)$/, "App version $1"],
    [/^доступна (.+) — обновите$/, "$1 is available — update"],
    [/^Автопроброс недоступен \\((.+)\\) — (.+)$/, "Automatic forwarding is unavailable ($1) — $2"],
    [/^Автопроброс недоступен — (.+)$/, "Automatic forwarding is unavailable — $1"],
    [/^Проверьте, что приложение запущено — (.+)$/, "Check that the app is running — $1"],
    [/^Версия: (.+)$/, "Version: $1"],
    [/^Порт комнаты: (.+), порт файлов: (.+)$/, "Room port: $1, file port: $2"],
    [/^Адреса компьютера: (.+)$/, "Computer addresses: $1"],
    [/^Вердикт: (.+)$/, "Verdict: $1"],
    [/^Что делать: (.+)$/, "What to do: $1"],
    [/^Шлюз (\\d+): (.+) — (.+)$/, "Gateway $1: $2 — $3"],
    [/^адрес: (.+)$/, "address: $1"],
    [/^внешний IP: (.+)$/, "external IP: $1"],
    [/^правил в таблице: (\\d+)$/, "rules in the table: $1"],
    [/^Пробный проброс: (.+)$/, "Trial forwarding: $1"],
    [/^\\(вариант (.+)\\)$/, "(variant $1)"],
    [/^Удалено своих старых правил: (\\d+)$/, "Own old rules removed: $1"],
    [/^Время проверки: (.+) c$/, "Check time: $1 s"],
    [/^Диагностика недоступна: (.+)$/, "Diagnostics are unavailable: $1"],
    [/^(.+) — отчёт скопирован$/, "$1 — the report has been copied"],
    [/^Код комнаты не распознан\\. Проверьте код \\(15 или (\\d+) символов\\) и попробуйте снова\\.$/,
      "The room code was not recognised. Check the code (15 or $1 characters) and try again."],
    [/^Код комнаты скопирован: (.+)$/, "Room code copied: $1"],
    [/^Код комнаты: (.+)$/, "Room code: $1"],
    [/^Теперь вас видят как «(.+)»$/, "You are now seen as “$1”"],
    [/^IP (.+) скопирован$/, "IP $1 copied"],
    [/^IP (.+) разбанен — участник может вернуться$/, "IP $1 unbanned — the participant can come back"],
    [/^В комнате: (\\d+) участника$/, "In the room: $1 participants"],
    [/^В комнате: (.+)$/, "In the room: $1"],
    [/^(.+) удалён\\(а\\) из комнаты$/, "$1 was removed from the room"],
    [/^(.+): бан по IP на 24 часа$/, "$1: IP ban for 24 hours"],
    [/^Пинг до участника: (\\d+) мс$/, "Ping to the participant: $1 ms"],
    [/^(\\d+)мс$/, "$1 ms"],
    [/^Удалить (.+)$/, "Remove $1"],
    [/^(.+) уже есть в списке\\.$/, "$1 is already in the list."],
    [/^Достигнут предел: (\\d+) серверов$/, "The limit is reached: $1 servers"],
    [/^STUN-сервер добавлен: (.+)$/, "STUN server added: $1"],
    [/^Камера (\\d+)$/, "Camera $1"],
    [/^Микрофон (\\d+)$/, "Microphone $1"],
    [/^Микрофон: (.+)$/, "Microphone: $1"],
    [/^Не удалось загрузить rnnoise\\.wasm \\(HTTP (\\d+)\\)$/, "Could not load rnnoise.wasm (HTTP $1)"],
    [/^(.+): звук отключён только у вас$/, "$1: the sound is muted for you only"],
    [/^(.+): звук снова включён$/, "$1: the sound is back on"],
    [/^(.+) теперь «(.+)»$/, "$1 is now “$2”"],
    [/^Связь с (.+) прервалась$/, "The connection with $1 was lost"],
    [/^Не удалось начать соединение с (.+)$/, "Could not start the connection with $1"],
    // ---------- кинозал ----------
    [/^\\[(.+)\\] поставил на паузу на (.+)$/, "[$1] paused at $2"],
    [/^\\[(.+)\\] запустил с (.+)$/, "[$1] started from $2"],
    [/^\\[(.+)\\] перемотал на (.+)$/, "[$1] seeked to $2"],
    [/^\\[(.+)\\] управляет просмотром$/, "[$1] controls the playback"],
    [/^\\[(.+)\\] остановил просмотр$/, "[$1] stopped the playback"],
    [/^\\[(.+)\\] включил «(.+)» — откройте «Кинозал», чтобы смотреть$/,
      "[$1] started “$2” — open “Cinema hall” to watch"],
    [/^\\[(.+)\\] включил «(.+)»$/, "[$1] started “$2”"],
    [/^Смотрит \\[(.+)\\]: «(.+)». Управляет ведущий\\.$/, "[$1] is watching: “$2”. The host controls it."],
    [/^Смотрят все: «(.+)». Пауза и перемотка синхронны у участников\\.$/,
      "Everyone is watching: “$1”. Pause and seeking are synchronised for all participants."],
    [/^В кинозале: «(.+)» — нажмите «Кинозал», чтобы присоединиться$/,
      "In the cinema hall: “$1” — press “Cinema hall” to join"],
    [/^Фильм включил (.+) — смотреть можно, менять нельзя$/, "$1 started the movie — you can watch but not change it"],
    [/^кинозал: ошибка воспроизведения \\((.+)\\)$/, "cinema hall: playback error ($1)"],
    [/^кинозал: поток не идёт \\((.+)\\)$/, "cinema hall: the stream is not running ($1)"],
    [/^Не удалось открыть ссылку: (.+)$/, "Could not open the link: $1"],
    [/^Не удалось открыть файл: (.+)$/, "Could not open the file: $1"],
    [/^Не удалось загрузить видео: (.+)$/, "Could not load the video: $1"],
    [/^Найдено фильмов: (\d+)$/, "Movies found: $1"],
    [/^Витрина Rutube: (\d+) из (\d+)$/, "Rutube showcase: $1 of $2"],
    [/^Витрина Rutube: (\d+)$/, "Rutube showcase: $1"],
    [/^Показано (\d+) из (\d+)$/, "Showing $1 of $2"],
    [/^Витрина недоступна: (.+)$/, "The showcase is unavailable: $1"],
    [/^Ищу по всем источникам: (.+)$/, "Searching all sources: $1"],
    [/^Каталог недоступен: (.+)$/, "The catalog is unavailable: $1"],
    [/^Готовлю поток: «(.+)»…$/, "Preparing the stream: “$1”…"],
    [/^Не удалось включить фильм: (.+)$/, "Could not start the movie: $1"],
    [/^Фильм включён: «(.+)»$/, "The movie is on: “$1”"],
    [/^(.+) · фильм$/, "$1 · movie"],
    [/^(.+) · сериал$/, "$1 · series"],
    [/^(\d+) ч (\d+) мин$/, "$1 h $2 min"],
    [/^(\d+) ч$/, "$1 h"],
    [/^(\d+) мин$/, "$1 min"],
    [/^(\d+) просмотров$/, "$1 views"],
    [/^(.+) млн просмотров$/, "$1 M views"],
    [/^(.+) тыс\. просмотров$/, "$1 K views"],
    [/^меньше минуты$/, "less than a minute"],
    // ---------- файлы ----------
    [/^Готовлю (.+) к отправке…$/, "Preparing $1 for sending…"],
    [/^Сохраняю в «Загрузки»: (.+)$/, "Saving to “Downloads”: $1"],
    [/^Сохраняю (.+)…$/, "Saving $1…"],
    [/^Скачиваю (.+)…$/, "Downloading $1…"],
    [/^Сохранено: (.+) \\((.+)\\)$/, "Saved: $1 ($2)"],
    [/^Сохранено: (.+)$/, "Saved: $1"],
    [/^Не удалось скачать: (.+)$/, "Could not download: $1"],
    [/^Не удалось отправить файл: (.+)$/, "Could not send the file: $1"],
    [/^Не удалось отправить картинку: (.+)$/, "Could not send the image: $1"],
    [/^Не удалось сохранить картинку: (.+)$/, "Could not save the image: $1"],
    [/^Картинка от (.+)$/, "Image from $1"],
    [/^Не удалось поделиться файлом: (.+)$/, "Could not share the file: $1"],
    [/^Не удалось отдать файл через сервер: (.+)$/, "Could not serve the file through the server: $1"],
    [/^За один раз можно отправить не больше (\\d+) файлов$/, "You can send no more than $1 files at once"],
    [/^Отправлено файлов: (\\d+)$/, "Files sent: $1"],
    [/^Не удалось задать пароль комнаты \\(HTTP (\\d+)\\)$/, "Could not set the room password (HTTP $1)"],
    [/^(\\d+) ч (\\d+) мин$/, "$1 h $2 min"],
    [/^(\\d+) мин$/, "$1 min"],
    [/^(\\d+) с$/, "$1 s"],
    [/^(\\d+) карта$/, "$1 card"],
    [/^(\\d+) карты$/, "$1 cards"],
    [/^(\\d+) карт$/, "$1 cards"],
    // ---------- кинозал: каталог, варианты и ключи ----------
    [/^Продолжить: (.+)$/, "Resume: $1"],
    // Избранное: счётчик на чипе и тосты добавления/удаления.
    [/^В избранном: (\d+)$/, "In favorites: $1"],
    [/^Добавлено в избранное: «(.+)»$/, "Added to favorites: “$1”"],
    [/^Убрано из избранного: «(.+)»$/, "Removed from favorites: “$1”"],
    [/^Смотрю серию (\d+)$/, "Watching episode $1"],
    [/^Сезон (\\d+)$/, "Season $1"],
    [/^Серия (\\d+)$/, "Episode $1"],
    [/^Плейлист · (\d+) серий$/, "Playlist · $1 episodes"],
    [/^Плейлист · (\d+) серии$/, "Playlist · $1 episodes"],
    [/^Плейлист · (\d+) серия$/, "Playlist · $1 episode"],
    // Факты карточки каталога: дата заливки на сайт и просмотры на сайте.
    [/^залито (\d{2}\.\d{2}\.\d{4})$/, "uploaded $1"],
    [/^(\d+) просм\.$/, "$1 views"],
    [/^(.+) тыс\. просм\.$/, "$1 K views"],
    [/^(.+) млн просм\.$/, "$1 M views"],
    [/^Готовлю поток: «(.+)»…$/, "Preparing the stream: “$1”…"],
    [/^Фильм включён: «(.+)»$/, "Movie started: “$1”"],
    [/^Не удалось включить фильм: (.+)$/, "Could not start the movie: $1"],
    [/^Ключи недоступны: (.+)$/, "Keys are unavailable: $1"],
    [/^Не удалось сохранить ключ: (.+)$/, "Could not save the key: $1"],
    [/^Код не получен: (.+)$/, "The code was not received: $1"],
    [/^Активация не подтверждена: (.+)$/, "The activation was not confirmed: $1"],
    [/^Введите код (.+) на сайте источника$/, "Enter the code $1 on the source website"],
    [/^Сохранено: (.+) — вставьте новый ключ, чтобы заменить$/,
      "Saved: $1 — paste a new key to replace it"],
  ];

  function detectSystemLang() {
    const list = [];
    if (Array.isArray(navigator.languages)) {
      list.push.apply(list, navigator.languages);
    }
    if (navigator.language) {
      list.push(navigator.language);
    }
    if (!list.length) {
      return "ru";
    }
    const first = String(list[0] || "").toLowerCase();
    return first.indexOf("ru") === 0 ? "ru" : "en";
  }

  function readLangChoice() {
    try {
      const stored = window.localStorage.getItem(LANG_KEY);
      return LANG_ORDER.indexOf(stored) >= 0 ? stored : "auto";
    } catch (error) {
      return "auto";
    }
  }

  // Перевод одной фразы. В русском режиме возвращается исходный текст.
  function t(key, vars) {
    const raw = String(key == null ? "" : key);
    let text = raw;
    if (vars && typeof vars === "object") {
      text = text.replace(/\{(\w+)\}/g, (match, name) =>
        Object.prototype.hasOwnProperty.call(vars, name) ? String(vars[name]) : match
      );
    }
    if (state.langResolved !== "en") {
      return text;
    }
    const exact = EN_TEXT[text];
    if (typeof exact === "string") {
      return exact;
    }
    for (let index = 0; index < EN_RULES.length; index += 1) {
      const rule = EN_RULES[index];
      if (rule[0].test(text)) {
        return text.replace(rule[0], rule[1]);
      }
    }
    return text;
  }

  function hasCyrillic(value) {
    return /[\u0400-\u04FF]/.test(String(value || ""));
  }

  // Один текстовый узел: запоминаем русский оригинал, показываем перевод.
  function translateTextNode(node) {
    if (!node) {
      return;
    }
    const value = node.nodeValue;
    if (!value || !/\S/.test(value)) {
      return;
    }
    const parent = node.parentElement;
    if (parent) {
      const tag = parent.tagName;
      if (tag === "SCRIPT" || tag === "STYLE" || tag === "TEXTAREA") {
        return;
      }
    }
    if (state.langResolved === "en") {
      if (!hasCyrillic(value)) {
        return;
      }
      node.__garnyRu = value;
      const trimmed = value.trim();
      // Многострочные подписи в разметке сравниваем по «сжатому» тексту:
      // в HTML переносы и отступы не видны, а в словаре их нет.
      const key = trimmed.replace(/\s+/g, " ");
      const next = t(key);
      if (next !== key) {
        const start = value.indexOf(trimmed);
        node.nodeValue = value.slice(0, start) + next + value.slice(start + trimmed.length);
      }
      return;
    }
    // Русский режим: возвращаем сохранённый оригинал.
    if (hasCyrillic(value)) {
      node.__garnyRu = null;
      return;
    }
    if (node.__garnyRu != null) {
      node.nodeValue = node.__garnyRu;
      node.__garnyRu = null;
    }
  }

  const I18N_ATTRS = ["title", "placeholder", "aria-label", "alt"];

  function translateAttr(el, name) {
    if (!el || !el.getAttribute || I18N_ATTRS.indexOf(name) < 0) {
      return;
    }
    const value = el.getAttribute(name);
    if (value == null || !String(value).trim()) {
      return;
    }
    const store = el.__garnyRuAttrs || (el.__garnyRuAttrs = {});
    if (state.langResolved === "en") {
      if (!hasCyrillic(value)) {
        return;
      }
      store[name] = value;
      const key = String(value).trim().replace(/\s+/g, " ");
      const next = t(key);
      if (next !== key) {
        el.setAttribute(name, next);
      }
      return;
    }
    const original = store[name];
    if (original != null) {
      el.setAttribute(name, original);
      delete store[name];
    }
  }

  // Обход поддерева: тексты и подписи атрибутов (title, placeholder, ...).
  function translateTree(root) {
    if (!root) {
      return;
    }
    const walk = (node) => {
      if (node.nodeType === 3) {
        translateTextNode(node);
        return;
      }
      if (node.nodeType !== 1) {
        return;
      }
      const tag = node.tagName;
      if (tag === "SCRIPT" || tag === "STYLE" || tag === "TEXTAREA") {
        return;
      }
      for (let index = 0; index < I18N_ATTRS.length; index += 1) {
        translateAttr(node, I18N_ATTRS[index]);
      }
      let child = node.firstChild;
      while (child) {
        const next = child.nextSibling;
        walk(child);
        child = next;
      }
    };
    walk(root);
  }

  let i18nObserver = null;

  // Динамика (тосты, карточки, чат) переводится на лету.
  function watchI18nMutations() {
    if (i18nObserver || typeof MutationObserver !== "function" || !document.body) {
      return;
    }
    i18nObserver = new MutationObserver((records) => {
      records.forEach((record) => {
        if (record.type === "characterData") {
          translateTextNode(record.target);
          return;
        }
        if (record.type === "attributes") {
          translateAttr(record.target, record.attributeName);
          return;
        }
        const added = record.addedNodes || [];
        for (let index = 0; index < added.length; index += 1) {
          translateTree(added[index]);
        }
      });
    });
    i18nObserver.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: I18N_ATTRS,
    });
  }

  function updateLangUi() {
    if (!ui.langBtn) {
      return;
    }
    const label = LANG_ICONS[state.lang] || "🌐";
    ui.langBtn.dataset.langChoice = state.lang;
    ui.langBtn.title =
      t("Язык интерфейса") + ": " + label + " (" + t("нажмите, чтобы сменить") + ")";
    ui.langBtn.setAttribute("aria-label", t("Язык интерфейса") + ": " + label);
    const icon = ui.langBtn.querySelector(".theme-btn-icon");
    if (icon) {
      icon.textContent = "🌐";
    }
    const text = ui.langBtn.querySelector(".theme-btn-label");
    if (text) {
      text.textContent = label;
    }
  }

  // Подпись кнопки темы и её подсказка зависят от языка интерфейса.
  function updateThemeUi() {
    if (!ui.themeBtn) {
      return;
    }
    const choice = THEME_ORDER.indexOf(state.theme) >= 0 ? state.theme : "auto";
    const label = t(THEME_LABELS[choice]);
    ui.themeBtn.dataset.themeChoice = choice;
    ui.themeBtn.title = t("Тема") + ": " + label + " (" + t("нажмите, чтобы сменить") + ")";
    ui.themeBtn.setAttribute("aria-label", t("Тема") + ": " + label);
    const text = ui.themeBtn.querySelector(".theme-btn-label");
    if (text) {
      text.textContent = label;
    }
  }

  // Открытые правила игры перерисовываем при смене языка.
  function refreshRulesModal() {
    if (state.rulesOpen) {
      showGameRules();
    }
  }

  // Перерисовка подписей, которые собираются в скрипте, а не в разметке.
  function refreshDynamicTexts() {
    const jobs = [
      updateLangUi,
      updateThemeUi,
      updateLocalCard,
      updateOwnPreview,
      updateRoomStatus,
      renderAvatarPicker,
      updateUpnpUi,
      renderStunServers,
      refreshRulesModal,
      // Тексты кнопки поиска и индикатора в шапке собираются в скрипте.
      () => emailRender(),
      // Подписи закладок избранного и счётчик на чипе тоже собираются в коде.
      () => cinemaFavoritesRefresh(),
    ];
    jobs.forEach((job) => {
      try {
        if (typeof job === "function") {
          job();
        }
      } catch (error) {
        /* блок ещё не готов — обновится сам при следующем событии */
      }
    });
  }

  function applyLang(choice, options) {
    const opts = options || {};
    const next = LANG_ORDER.indexOf(choice) >= 0 ? choice : "auto";
    state.lang = next;
    state.langResolved = next === "auto" ? detectSystemLang() : next;
    const root = document.documentElement;
    if (root) {
      root.setAttribute("lang", state.langResolved === "en" ? "en" : "ru");
      root.setAttribute("data-lang", next);
    }
    if (!opts.silent) {
      try {
        window.localStorage.setItem(LANG_KEY, next);
      } catch (error) {
        /* приватный режим браузера может запрещать localStorage */
      }
    }
    // Наблюдатель ставим до обновления динамики: подписи, собранные в скрипте,
    // тоже должны попасть под перевод сразу, а не только после перезагрузки.
    watchI18nMutations();
    translateTree(document.body);
    refreshDynamicTexts();
  }

  function cycleLang() {
    const index = Math.max(0, LANG_ORDER.indexOf(state.lang));
    const next = LANG_ORDER[(index + 1) % LANG_ORDER.length];
    applyLang(next);
    showToast(t("Язык") + ": " + LANG_ICONS[next]);
  }

  function setupLang() {
    applyLang(readLangChoice(), { silent: true });
    if (ui.langBtn) {
      ui.langBtn.addEventListener("click", cycleLang);
    }
    const mql = themeMedia();
    if (mql) {
      const onChange = () => {
        if (state.lang === "auto") {
          applyLang("auto", { silent: true });
        }
      };
      if (typeof mql.addEventListener === "function") {
        mql.addEventListener("change", onChange);
      } else if (typeof mql.addListener === "function") {
        mql.addListener(onChange);
      }
    }
  }

  // Настройки гостя в браузере живут только в его localStorage:
  // сервер хоста не узнаёт, что ввёл гость на своём устройстве.
  function readGuestConfig() {
    try {
      const raw = window.localStorage.getItem(GUEST_STORE_KEY);
      if (!raw) {
        return {};
      }
      const data = JSON.parse(raw);
      return data && typeof data === "object" ? data : {};
    } catch (error) {
      return {};
    }
  }

  function writeGuestConfig(patch) {
    try {
      const data = Object.assign(readGuestConfig(), patch || {});
      window.localStorage.setItem(GUEST_STORE_KEY, JSON.stringify(data));
    } catch (error) {
      /* приватный режим браузера — настройки не сохраняем */
    }
  }

  // Чистая ссылка: адресные параметры приглашения не нужны и удаляются из строки.
  function clearInviteQuery() {
    try {
      const url = new URL(window.location.href);
      const keys = ["join", "name", "nick", "user", "username", "password", "pw", "pass"];
      let changed = false;
      keys.forEach((key) => {
        if (url.searchParams.has(key)) {
          url.searchParams.delete(key);
          changed = true;
        }
      });
      if (changed) {
        window.history.replaceState(null, "", url.pathname + url.hash);
      }
    } catch (error) {
      /* history может быть недоступна — не критично */
    }
  }


  Object.defineProperty(state, "remoteStream", {
    get: () => firstPeer()?.remoteStream || null,
  });
  Object.defineProperty(state, "remoteId", {
    get: () => firstPeer()?.id || null,
  });
  Object.defineProperty(state, "pc", {
    get: () => firstPeer()?.pc || null,
  });
  Object.defineProperty(state, "remoteCamOn", {
    get: () => Boolean(firstPeer()?.camOn),
  });
  Object.defineProperty(state, "remoteMicOn", {
    get: () => Boolean(firstPeer()?.micOn),
  });

  function firstPeer() {
    for (const peer of state.peers.values()) {
      return peer;
    }
    return null;
  }

  function peerList() {
    return Array.from(state.peers.values());
  }

  // -------------------------------- Утилиты -------------------------------- //
  let toastTimer = 0;

  function showToast(message) {
    if (!ui.toast || !message) {
      return;
    }
    // Показ всегда идёт через словарь: тосты собираются в коде по-русски.
    ui.toast.textContent = t(message);
    ui.toast.classList.add("is-visible");
    window.clearTimeout(toastTimer);
    toastTimer = window.setTimeout(() => {
      ui.toast.classList.remove("is-visible");
    }, 3200);
  }

  function cleanName(raw) {
    const text = String(raw || "")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, MAX_NAME_LENGTH);
    return text || DEFAULT_NAME;
  }

  function initialOf(name) {
    const text = String(name || "").trim();
    return text ? text.charAt(0) : "?";
  }

  // --------------------------- Аватарки участников -------------------------- //
  // Восемь лёгких встроенных SVG-аватарок в одном стиле с маскотом GarnyDS:
  // круглая подложка, голова, уши и глаза. Рисунок не зависит от темы, поэтому
  // одинаково читается и в тёмном, и в светлом оформлении. «Авто» — случайный
  // зверь, которого сервер подбирает при входе (по возможности не повторяя
  // аватарки других участников комнаты).
  const AVATAR_KEY = "garnyds.avatar";
  const AVATAR_AUTO = "auto";
  const AVATAR_COUNT = 8;

  // Каждый рисунок собран из простых фигур: правка одной строки не ломает вид.
  function avatarFace(parts) {
    return (
      '<svg class="avatar-face" viewBox="0 0 80 80" aria-hidden="true" focusable="false">' +
      parts.join("") +
      "</svg>"
    );
  }

  const AVATARS = [
    {
      id: "bear",
      title: { ru: "Медведь", en: "Bear" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#2f7a5b"/>',
        '<circle cx="20" cy="25" r="10" fill="#8a5a2b"/>',
        '<circle cx="60" cy="25" r="10" fill="#8a5a2b"/>',
        '<circle cx="20" cy="25" r="4.6" fill="#5f3b18"/>',
        '<circle cx="60" cy="25" r="4.6" fill="#5f3b18"/>',
        '<ellipse cx="40" cy="45" rx="23" ry="21" fill="#8a5a2b"/>',
        '<ellipse cx="40" cy="54" rx="12.5" ry="10.5" fill="#e9cfa8"/>',
        '<circle cx="31" cy="41" r="3.4" fill="#20160e"/>',
        '<circle cx="49" cy="41" r="3.4" fill="#20160e"/>',
        '<circle cx="32.2" cy="39.8" r="1.1" fill="#ffffff"/>',
        '<circle cx="50.2" cy="39.8" r="1.1" fill="#ffffff"/>',
        '<ellipse cx="40" cy="51" rx="3.4" ry="2.6" fill="#20160e"/>',
        '<path d="M40 54v3M40 57c-2 2-4.6 2-6 .4M40 57c2 2 4.6 2 6 .4" fill="none" stroke="#20160e" stroke-width="1.6" stroke-linecap="round"/>',
      ]),
    },
    {
      id: "fox",
      title: { ru: "Лис", en: "Fox" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#1f4f6b"/>',
        '<path d="M17 32 20 9l15 12z" fill="#e0662a"/>',
        '<path d="M63 32 60 9 45 21z" fill="#e0662a"/>',
        '<path d="M20 12l4 15-9 2z" fill="#3a2216"/>',
        '<path d="M60 12l-4 15 9 2z" fill="#3a2216"/>',
        '<ellipse cx="40" cy="45" rx="22" ry="20" fill="#e0662a"/>',
        '<path d="M40 65c-10 0-16-8-16-15 0-5 7-9 16-9s16 4 16 9c0 7-6 15-16 15z" fill="#fdf0e3"/>',
        '<circle cx="31" cy="41" r="3.2" fill="#20160e"/>',
        '<circle cx="49" cy="41" r="3.2" fill="#20160e"/>',
        '<circle cx="32.2" cy="39.8" r="1" fill="#ffffff"/>',
        '<circle cx="50.2" cy="39.8" r="1" fill="#ffffff"/>',
        '<ellipse cx="40" cy="55" rx="3.2" ry="2.4" fill="#20160e"/>',
        '<path d="M40 58v2.6" stroke="#20160e" stroke-width="1.6" stroke-linecap="round"/>',
      ]),
    },
    {
      id: "owl",
      title: { ru: "Сова", en: "Owl" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#2d2a54"/>',
        '<path d="M20 26 16 11l13 7z" fill="#7b6bb5"/>',
        '<path d="M60 26 64 11 51 18z" fill="#7b6bb5"/>',
        '<ellipse cx="40" cy="44" rx="23" ry="22" fill="#7b6bb5"/>',
        '<ellipse cx="40" cy="55" rx="14" ry="12" fill="#c9c0ea"/>',
        '<circle cx="30" cy="38" r="9" fill="#f6f3ff"/>',
        '<circle cx="50" cy="38" r="9" fill="#f6f3ff"/>',
        '<circle cx="30" cy="38" r="4.2" fill="#201a33"/>',
        '<circle cx="50" cy="38" r="4.2" fill="#201a33"/>',
        '<circle cx="31.5" cy="36.4" r="1.4" fill="#ffffff"/>',
        '<circle cx="51.5" cy="36.4" r="1.4" fill="#ffffff"/>',
        '<path d="M40 44l-5 6h10z" fill="#ffb347"/>',
      ]),
    },
    {
      id: "wolf",
      title: { ru: "Волк", en: "Wolf" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#22313f"/>',
        '<path d="M18 32 17 10l15 11z" fill="#6f7c8a"/>',
        '<path d="M62 32 63 10 48 21z" fill="#6f7c8a"/>',
        '<ellipse cx="40" cy="44" rx="22" ry="21" fill="#6f7c8a"/>',
        '<path d="M40 66c-9 0-15-8-15-15 0-6 6-9 15-9s15 3 15 9c0 7-6 15-15 15z" fill="#dfe6ee"/>',
        '<circle cx="31" cy="41" r="3.4" fill="#121820"/>',
        '<circle cx="49" cy="41" r="3.4" fill="#121820"/>',
        '<circle cx="32.2" cy="39.6" r="1.1" fill="#ffffff"/>',
        '<circle cx="50.2" cy="39.6" r="1.1" fill="#ffffff"/>',
        '<ellipse cx="40" cy="55" rx="3.6" ry="2.6" fill="#121820"/>',
        '<path d="M40 58v3M40 61c-2 1.8-4.4 1.8-5.8.4M40 61c2 1.8 4.4 1.8 5.8.4" fill="none" stroke="#121820" stroke-width="1.6" stroke-linecap="round"/>',
      ]),
    },
    {
      id: "cat",
      title: { ru: "Кот", en: "Cat" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#3a2f45"/>',
        '<path d="M19 33 18 12l14 10z" fill="#9aa0ad"/>',
        '<path d="M61 33 62 12 48 22z" fill="#9aa0ad"/>',
        '<path d="M21 15l3 13-7 1z" fill="#ef8fa3"/>',
        '<path d="M59 15l-3 13 7 1z" fill="#ef8fa3"/>',
        '<ellipse cx="40" cy="45" rx="22" ry="20" fill="#9aa0ad"/>',
        '<ellipse cx="40" cy="55" rx="12" ry="9" fill="#f0f2f6"/>',
        '<circle cx="31" cy="42" r="3.2" fill="#1c2027"/>',
        '<circle cx="49" cy="42" r="3.2" fill="#1c2027"/>',
        '<circle cx="32.2" cy="40.6" r="1" fill="#ffffff"/>',
        '<circle cx="50.2" cy="40.6" r="1" fill="#ffffff"/>',
        '<path d="M40 51l-2.6 2.4h5.2z" fill="#ef8fa3"/>',
        '<path d="M26 50h9M26 54h9M45 50h9M45 54h9" stroke="#5b6270" stroke-width="1.4" stroke-linecap="round" opacity="0.8"/>',
      ]),
    },
    {
      id: "raccoon",
      title: { ru: "Енот", en: "Raccoon" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#2b3a3a"/>',
        '<circle cx="19" cy="26" r="9" fill="#8c96a3"/>',
        '<circle cx="61" cy="26" r="9" fill="#8c96a3"/>',
        '<circle cx="19" cy="26" r="4.4" fill="#4b5560"/>',
        '<circle cx="61" cy="26" r="4.4" fill="#4b5560"/>',
        '<ellipse cx="40" cy="45" rx="22" ry="20" fill="#8c96a3"/>',
        '<path d="M18 40c4-8 13-10 22-10s18 2 22 10c-4 8-13 10-22 10s-18-2-22-10z" fill="#2c3138"/>',
        '<circle cx="31" cy="41" r="4" fill="#f4f6f8"/>',
        '<circle cx="49" cy="41" r="4" fill="#f4f6f8"/>',
        '<circle cx="31" cy="41" r="2" fill="#12161a"/>',
        '<circle cx="49" cy="41" r="2" fill="#12161a"/>',
        '<ellipse cx="40" cy="55" rx="11" ry="8" fill="#e6ebef"/>',
        '<ellipse cx="40" cy="52" rx="3.2" ry="2.4" fill="#1b1f24"/>',
      ]),
    },
    {
      id: "raven",
      title: { ru: "Ворон", en: "Raven" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#1a1d2b"/>',
        '<ellipse cx="40" cy="44" rx="22" ry="21" fill="#3a4256"/>',
        '<path d="M18 30c2-8 8-13 14-14l-6 16z" fill="#2b3244"/>',
        '<path d="M62 30c-2-8-8-13-14-14l6 16z" fill="#2b3244"/>',
        '<circle cx="31" cy="40" r="3.6" fill="#e9edf7"/>',
        '<circle cx="49" cy="40" r="3.6" fill="#e9edf7"/>',
        '<circle cx="31" cy="40" r="1.8" fill="#101520"/>',
        '<circle cx="49" cy="40" r="1.8" fill="#101520"/>',
        '<path d="M40 46l-6 10h12z" fill="#8d99b5"/>',
        '<path d="M22 52c6 3 12 4 18 4s12-1 18-4" fill="none" stroke="#5b6580" stroke-width="1.6" stroke-linecap="round" opacity="0.7"/>',
      ]),
    },
    {
      id: "lynx",
      title: { ru: "Рысь", en: "Lynx" },
      svg: avatarFace([
        '<circle cx="40" cy="40" r="39" fill="#4a3a26"/>',
        '<path d="M18 32 20 13l14 9z" fill="#c49a5b"/>',
        '<path d="M62 32 60 13 46 22z" fill="#c49a5b"/>',
        '<path d="M20 13l1 8-4-2z" fill="#2c2114"/>',
        '<path d="M60 13l-1 8 4-2z" fill="#2c2114"/>',
        '<ellipse cx="40" cy="45" rx="22" ry="20" fill="#c49a5b"/>',
        '<ellipse cx="40" cy="55" rx="13" ry="10" fill="#f2e4c9"/>',
        '<circle cx="31" cy="41" r="3.4" fill="#241a10"/>',
        '<circle cx="49" cy="41" r="3.4" fill="#241a10"/>',
        '<circle cx="32.2" cy="39.6" r="1.1" fill="#ffffff"/>',
        '<circle cx="50.2" cy="39.6" r="1.1" fill="#ffffff"/>',
        '<path d="M40 50l-3 2.6h6z" fill="#c96b62"/>',
        '<path d="M40 53v3M40 56c-2 1.8-4.4 1.8-5.8.4M40 56c2 1.8 4.4 1.8 5.8.4" fill="none" stroke="#241a10" stroke-width="1.6" stroke-linecap="round"/>',
      ]),
    },
  ];

  function avatarIndexValid(value) {
    return Number.isInteger(value) && value >= 0 && value < AVATAR_COUNT;
  }

  // null — режим «Случайная (Авто)», иначе номер аватарки 0..7.
  function normalizeAvatarChoice(raw) {
    if (raw === null || raw === undefined) {
      return null;
    }
    if (typeof raw === "number") {
      return avatarIndexValid(raw) ? raw : null;
    }
    const text = String(raw).trim();
    if (!text || text === AVATAR_AUTO || text === "-1") {
      return null;
    }
    const num = Number.parseInt(text, 10);
    return avatarIndexValid(num) ? num : null;
  }

  function readAvatarChoice() {
    try {
      return normalizeAvatarChoice(window.localStorage.getItem(AVATAR_KEY));
    } catch (error) {
      return null;
    }
  }

  function writeAvatarChoice(value) {
    try {
      const norm = normalizeAvatarChoice(value);
      window.localStorage.setItem(AVATAR_KEY, norm == null ? AVATAR_AUTO : String(norm));
    } catch (error) {
      /* приватный режим браузера может запрещать localStorage */
    }
  }

  function avatarSvg(index) {
    const item = AVATARS[Number(index)];
    return item ? item.svg : "";
  }

  function avatarTitle(index) {
    const item = AVATARS[Number(index)];
    if (!item) {
      return "";
    }
    const lang = state && state.langResolved === "en" ? "en" : "ru";
    return (item.title && item.title[lang]) || item.title.ru;
  }

  // Что отправить серверу: номер аватарки или «auto» (пусть выберет сам).
  function avatarWireValue() {
    return state.avatarChoice == null ? AVATAR_AUTO : String(state.avatarChoice);
  }

  // Аватарка, которую видит сам участник: своя, иначе назначенная сервером.
  function ownAvatarIndex() {
    if (state.avatarChoice != null) {
      return state.avatarChoice;
    }
    return avatarIndexValid(state.avatarIndex) ? state.avatarIndex : null;
  }

  // Компактный бейдж рядом с именем: SVG-аватарка, а если её нет —
  // первая буква имени (совместимость со старыми клиентами комнаты).
  function paintAvatarBadge(el, index, name) {
    if (!el) {
      return;
    }
    const svg = avatarSvg(index);
    el.classList.toggle("is-svg", Boolean(svg));
    if (svg) {
      if (el.__garnyAvatar !== index) {
        el.innerHTML = svg;
        el.__garnyAvatar = index;
      }
      el.title = avatarTitle(index);
      el.hidden = false;
      return;
    }
    el.__garnyAvatar = null;
    el.textContent = initialOf(name);
    el.title = "";
    el.hidden = false;
  }

  function applyOwnAvatar() {
    paintAvatarBadge(ui.localAvatar, ownAvatarIndex(), state.name);
  }

  function escapeAttrText(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/"/g, "&quot;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  // Галерея аватарок в главном меню: восемь зверей и «Авто».
  function renderAvatarPicker() {
    if (!ui.avatarPicker) {
      return;
    }
    const current = state.avatarChoice;
    const buttons = [
      '<button type="button" class="avatar-pick is-auto" data-avatar="auto" aria-pressed="' +
        (current == null ? "true" : "false") +
        '" aria-label="' + escapeAttrText(t("Авто")) + '" title="' +
        escapeAttrText(t("Случайная аватарка")) + '"><span class="avatar-pick-dice">🎲</span></button>',
    ];
    AVATARS.forEach((item, index) => {
      buttons.push(
        '<button type="button" class="avatar-pick" data-avatar="' + index + '"' +
          ' aria-pressed="' + (current === index ? "true" : "false") + '"' +
          ' aria-label="' + escapeAttrText(item.title.ru) + '"' +
          ' title="' + escapeAttrText(avatarTitle(index)) + '">' +
          item.svg +
          "</button>"
      );
    });
    setHtml(ui.avatarPicker, buttons.join(""));
  }

  // Выбор аватарки: сохраняем на устройстве, в конфиге хоста и сообщаем комнате.
  function selectAvatar(choice) {
    const next = normalizeAvatarChoice(choice);
    state.avatarChoice = next;
    writeAvatarChoice(next);
    saveConfig({ avatar_index: next == null ? -1 : next });
    renderAvatarPicker();
    updateOwnPreview();
    if (state.inCall) {
      sendAvatarUpdate();
    }
  }

  // Смена аватарки в комнате: сервер обновит её у всех участников.
  function sendAvatarUpdate() {
    if (!state.ws || state.ws.readyState !== 1) {
      return;
    }
    sendSignal({ type: "hello", name: state.name, avatar: avatarWireValue() });
  }

  function setupAvatarPicker() {
    let stored = null;
    try {
      stored = window.localStorage.getItem(AVATAR_KEY);
    } catch (error) {
      stored = null;
    }
    state.avatarChoice = normalizeAvatarChoice(stored);
    if (stored == null && avatarIndexValid(Number(config.avatar_index))) {
      // Выбор ещё не сделан на этом устройстве — берём сохранённый в конфиге.
      state.avatarChoice = Number(config.avatar_index);
    }
    if (ui.avatarPicker) {
      ui.avatarPicker.addEventListener("click", (event) => {
        const target = event.target;
        const button = target && target.closest ? target.closest("[data-avatar]") : null;
        if (!button) {
          return;
        }
        selectAvatar(button.getAttribute("data-avatar"));
      });
    }
    renderAvatarPicker();
    applyOwnAvatar();
  }

  function humanSize(bytes) {
    const value = Number(bytes) || 0;
    if (value <= 0) {
      return "0 Б";
    }
    const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
    const index = Math.min(
      units.length - 1,
      Math.floor(Math.log(value) / Math.log(1024))
    );
    const size = value / Math.pow(1024, index);
    const pretty = size >= 10 || index === 0 ? Math.round(size) : size.toFixed(1);
    return `${pretty} ${units[index]}`;
  }

  function normalizePort(raw, fallback = DEFAULT_PORT) {
    const text = String(raw ?? "").trim();
    if (!text) {
      return fallback;
    }
    const number = Number.parseInt(text, 10);
    if (!Number.isFinite(number) || number < 1 || number > 65535) {
      return fallback;
    }
    return number;
  }

  function parseTarget(ipRaw, portRaw) {
    let ip = String(ipRaw || "").trim();
    let port = normalizePort(portRaw, state.joinPort || DEFAULT_PORT);
    if (!ip) {
      return { ip: "", port };
    }
    const scheme = ip.match(/^(?:wss?|https?):\/\//i);
    if (scheme) {
      ip = ip.slice(scheme[0].length);
    }
    ip = ip.replace(/\/.*$/, "");
    const colon = ip.lastIndexOf(":");
    if (colon > -1) {
      const tail = ip.slice(colon + 1);
      if (/^\d{1,5}$/.test(tail)) {
        port = normalizePort(tail, port);
        ip = ip.slice(0, colon);
      }
    }
    return { ip: ip.replace(/^\[|\]$/g, ""), port };
  }
  // ------------------------------- Конфигурация ----------------------------- //
  let config = {
    last_code: "",
    last_name: "",
    port: DEFAULT_PORT,
    volume: 100,
    room_password: "",
    // Аватарка: -1 — «Авто» (сервер выберет сам), иначе номер 0..7.
    avatar_index: -1,
  };

  async function loadConfig() {
    if (state.guestView) {
      // Гость в браузере: только свои локальные настройки, сервер хоста не читаем.
      const local = readGuestConfig();
      config = Object.assign({}, config, local, {
        last_code: "",
        port: DEFAULT_PORT,
      });
      config.room_password = String(local.room_password || "");
      config.last_name = String(local.last_name || "");
      return config;
    }
    try {
      const response = await fetch("/api/config", { cache: "no-store" });
      if (response.ok) {
        const data = await response.json();
        if (data && typeof data === "object") {
          config = Object.assign(config, data);
        }
      }
    } catch (error) {
      /* конфигурация не критична */
    }
    return config;
  }

  let configTimer = 0;
  let configQueue = {};

  function saveConfig(patch, options) {
    const immediate = Boolean(options && options.immediate);
    Object.assign(config, patch);
    if (state.guestView) {
      // Гость ничего не пишет на сервер хоста — только в свой localStorage.
      writeGuestConfig(patch);
      configQueue = {};
      window.clearTimeout(configTimer);
      return;
    }
    configQueue = Object.assign(configQueue, patch);
    window.clearTimeout(configTimer);
    const flush = () => {
      const payload = configQueue;
      configQueue = {};
      fetch("/api/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }).catch(() => {});
    };
    if (immediate) {
      flush();
      return;
    }
    configTimer = window.setTimeout(flush, 400);
  }

  function saveConfigNow(patch) {
    saveConfig(patch, { immediate: true });
  }

  async function copyText(text) {
    const value = String(text || "");
    if (!value) {
      return false;
    }
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(value);
        return true;
      }
    } catch (error) {
      /* переходим к запасному варианту */
    }
    try {
      const area = document.createElement("textarea");
      area.value = value;
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      const ok = document.execCommand("copy");
      document.body.removeChild(area);
      if (ok) {
        return true;
      }
    } catch (error) {
      /* переходим к системному буферу окна */
    }
    const api = desktopApi();
    if (api && typeof api.copy_text === "function") {
      try {
        const ok = await api.copy_text(value);
        return Boolean(ok);
      } catch (error) {
        return false;
      }
    }
    return false;
  }

  function markCopied(button, label, defaultText) {
    if (!button || !label) {
      return;
    }
    button.classList.add("copied");
    label.textContent = "Скопировано";
    window.setTimeout(() => {
      button.classList.remove("copied");
      label.textContent = defaultText;
    }, 1800);
  }

  function setStatus(text, kind) {
    // Строки состояния тоже собираются в коде — прогоняем через словарь.
    const shown = t(text);
    if (ui.statusText) {
      ui.statusText.textContent = shown;
    }
    if (ui.statusDot) {
      ui.statusDot.className = `status-dot ${kind || "pending"}`;
    }
  }

  // ---------------------------------- Ник ----------------------------------- //
  function readNameFromInput() {
    return cleanName(ui.nameInput ? ui.nameInput.value : state.name);
  }

  function applyOwnIdentity(name) {
    state.name = cleanName(name);
    if (ui.nameInput) {
      ui.nameInput.value = state.name;
    }
    if (ui.localName) {
      ui.localName.textContent = state.name;
    }
    if (ui.localAvatar) {
      applyOwnAvatar();
    }
  }

  function sendRename(name) {
    const clean = cleanName(name);
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      applyOwnIdentity(clean);
      return;
    }
    state.ws.send(JSON.stringify({ type: "rename", name: clean }));
    applyOwnIdentity(clean);
    saveConfig({ last_name: clean });
  }

  function promptRename() {
    if (!state.inCall) {
      return;
    }
    const next = window.prompt("Ваше имя в комнате:", state.name);
    if (next === null) {
      return;
    }
    const clean = cleanName(next);
    if (clean === state.name) {
      return;
    }
    sendRename(clean);
    showToast(`Теперь вас видят как «${clean}»`);
  }
  // ----------------------------- Сетевые данные ----------------------------- //
  function addressLabel(ip) {
    const labels = (state.network && state.network.labels) || {};
    return labels[ip] || "сеть";
  }

  // Подменные адреса TUN-клиентов (198.18/15): снаружи недоступны.
  function tunnelProxyIps() {
    const network = state.network || {};
    return Array.isArray(network.tunnelIps) ? network.tunnelIps : [];
  }

  function renderAddressOptions() {
    if (!ui.ipSelect) {
      return;
    }
    const network = state.network || {};
    const ips = Array.isArray(network.ips) ? network.ips : [];
    const previous = ui.ipSelect.value;
    const external = upnpAddress();
    const externalIp = external ? external.split(":")[0] : "";
    ui.ipSelect.innerHTML = "";
    const values = [];
    if (externalIp && !ips.includes(externalIp)) {
      const option = document.createElement("option");
      option.value = externalIp;
      option.textContent = "Интернет (внешний IP через UPnP)";
      ui.ipSelect.appendChild(option);
      values.push(externalIp);
    }
    ips.forEach((ip) => {
      const option = document.createElement("option");
      option.value = ip;
      option.textContent =
        ip === externalIp ? "Интернет (внешний IP через UPnP)" : addressLabel(ip);
      ui.ipSelect.appendChild(option);
      values.push(ip);
    });
    if (values.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "Нет доступных адресов";
      ui.ipSelect.appendChild(option);
      return;
    }
    if (state.addressPinned && values.includes(previous)) {
      ui.ipSelect.value = previous;
    } else if (externalIp && values.includes(externalIp)) {
      ui.ipSelect.value = externalIp;
    } else {
      ui.ipSelect.value = values.includes(previous) ? previous : values[0];
    }
  }

  async function refreshNetwork() {
    try {
      const response = await fetch("/api/network", { cache: "no-store" });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      state.network = await response.json();
    } catch (error) {
      state.network = null;
      if (ui.localNetInfo) {
        ui.localNetInfo.textContent = "Локальный сервер недоступен";
      }
      if (ui.localStatusDot) {
        ui.localStatusDot.className = "status-dot warn";
      }
      if (ui.hostHint) {
        ui.hostHint.textContent = "Не удалось получить список адресов";
      }
      return null;
    }

    const network = state.network || {};
    if (network.upnp && network.upnp.tried && !(state.upnp && state.upnp.tried)) {
      state.upnp = network.upnp;
    }

    renderAddressOptions();

    if (ui.hostHint) {
      ui.hostHint.textContent = upnpAddress()
        ? "Порт открыт на роутере — приглашение работает и из интернета."
        : "Приглашение работает в домашней сети; для интернета включите UPnP или виртуальную сеть.";
    }
    if (ui.localNetInfo) {
      ui.localNetInfo.textContent = "Локальный сервер запущен";
    }
    if (ui.localStatusDot) {
      ui.localStatusDot.className = "status-dot ok";
    }
    updateUpnpUi();
    // Код комнаты привязан к показанному адресу: при смене сети он новый.
    roomCode(false).catch(() => null);
    // Список адресов пригодился серверу комнаты: сообщаем его, если уже в звонке.
    announceOwnHosts();
    return network;
  }

  // ------------------------------ Версия в меню ----------------------------- //
  // Цифра версии приходит с сервера (/api/version) и обновляется сама:
  // при старте, затем каждую минуту и сразу при возврате фокуса в окно,
  // без перезапуска приложения.
  const VERSION_REFRESH_MS = 60000;
  let versionTimer = null;
  let versionListenersBound = false;

  function renderVersion(data) {
    if (!ui.appVersion) {
      return;
    }
    const current = String((data && (data.current || data.version)) || "").trim();
    const latest = String((data && data.latest) || "").trim();
    const status = String((data && data.status) || "").trim();
    ui.appVersion.textContent = current ? `v${current}` : "v—";
    ui.appVersion.dataset.status = status;
    // В главном меню показываем только номер версии: сравнение версий
    // («эта новее», «последняя версия») не выводится — подпись появляется
    // лишь когда действительно есть обновление.
    const hasUpdate = Boolean(current && status === "update" && latest);
    if (!current) {
      ui.appVersion.title = "Версия приложения недоступна";
    } else if (hasUpdate) {
      ui.appVersion.title = `Версия приложения ${current}, доступна ${latest} — обновите`;
    } else {
      ui.appVersion.title = `Версия приложения ${current}`;
    }
    if (!ui.appVersionNote) {
      return;
    }
    let text = "";
    let extra = "";
    if (!current) {
      text = "версия недоступна";
      extra = "is-error";
    } else if (hasUpdate) {
      text = `доступна ${latest} — обновите`;
      extra = "is-update";
    }
    ui.appVersionNote.textContent = text;
    ui.appVersionNote.className = extra ? `version-note ${extra}` : "version-note";
    ui.appVersionNote.hidden = !text;
  }

  async function refreshVersion() {
    try {
      const response = await fetch("/api/version", { cache: "no-store" });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      state.version = await response.json();
      renderVersion(state.version);
      // Заодно узнаём, не вышла ли новая версия приложения. Браузерному
      // гостю обновления хоста не нужны — статус не запрашиваем.
      if (!state.guestView) {
        refreshUpdateStatus();
      }
      return state.version;
    } catch (error) {
      state.version = null;
      renderVersion(null);
      return null;
    }
  }

  function startVersionRefresh() {
    refreshVersion();
    if (versionTimer) {
      clearInterval(versionTimer);
    }
    versionTimer = setInterval(refreshVersion, VERSION_REFRESH_MS);
    if (versionListenersBound) {
      return;
    }
    versionListenersBound = true;
    // Возврат к окну (после сворачивания, переключения вкладок или выхода
    // из полноэкранного режима) сразу перечитывает версию, не дожидаясь
    // очередного тика таймера.
    window.addEventListener("focus", () => {
      refreshVersion();
    });
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        refreshVersion();
      }
    });
  }

  // ------------------------ Обновление приложения --------------------------- //
  // Сервер (app/updater.py) сам проверяет GitHub, скачивает установщик и
  // запускает его. Интерфейс только показывает состояние и запускает действия:
  // GET /api/update/status, POST /api/update/check, POST /api/update/install.
  const UPDATE_POLL_MS = 1500;
  let updateTimer = null;
  let updateActionPending = false;
  // Версия, которую человек отложил: окно само больше не всплывает, пока не
  // выйдет следующая версия. Хранится в localStorage, как настройки звука,
  // чтобы переживать перезапуск приложения.
  const UPDATE_DEFER_KEY = "garnyds.update.deferred";

  function updateDeferredVersion() {
    try {
      return String(window.localStorage.getItem(UPDATE_DEFER_KEY) || "").trim();
    } catch (error) {
      /* localStorage может быть недоступен */
      return "";
    }
  }

  function deferUpdate(version) {
    const value = String(version || "").trim();
    if (!value) {
      return;
    }
    try {
      window.localStorage.setItem(UPDATE_DEFER_KEY, value);
    } catch (error) {
      /* приватный режим браузера может запрещать localStorage */
    }
  }

  function updateInfo() {
    if (!state.update || typeof state.update !== "object") {
      state.update = {};
    }
    return state.update;
  }

  function updateStageText(data) {
    const stage = String((data && data.stage) || "idle");
    const percent = Math.max(
      0,
      Math.min(100, Math.round(Number(data && data.percent) || 0))
    );
    if (stage === "checking") {
      return t("Проверяю обновление…");
    }
    if (stage === "downloading") {
      return t("Скачиваю обновление… {percent}%", { percent });
    }
    if (stage === "ready") {
      return t("Обновление скачано — можно устанавливать.");
    }
    if (stage === "installing") {
      return t("Устанавливаю… приложение перезапустится.");
    }
    if (stage === "error") {
      const reason = String((data && data.error) || "").trim();
      return t("Ошибка обновления: {error}", {
        error: reason || t("Сервер не принял запрос"),
      });
    }
    const checked = Number((data && data.checkedAt) || 0);
    const latest = String((data && data.latest) || "").trim();
    if (stage === "idle" && checked > 0 && !latest) {
      return t("Релиз на GitHub ещё не опубликован или у вас последняя версия.");
    }
    return "";
  }

  function renderUpdate(data) {
    const info = data && typeof data === "object" ? data : {};
    state.update = info;
    const current = String(info.current || "").trim();
    const latest = String(info.latest || "").trim();
    const stage = String(info.stage || "idle").trim();
    const mode = String(info.mode || "none").trim();
    const percent = Math.max(
      0,
      Math.min(100, Math.round(Number(info.percent) || 0))
    );
    const checkedAt = Number(info.checkedAt || 0);
    const available = Boolean(info.available) && !state.guestView;
    const busy =
      stage === "checking" || stage === "downloading" || stage === "installing";

    // Кнопка «Обновить» в шапке: видна всегда, точка загорается при обновлении.
    if (ui.updateBtn) {
      ui.updateBtn.classList.toggle("is-new", available);
      ui.updateBtn.classList.toggle(
        "is-busy",
        stage === "checking" || stage === "downloading"
      );
      ui.updateBtn.classList.toggle("is-error", stage === "error");
      let title = t("Проверить обновления");
      if (stage === "checking") {
        title = t("Проверяю обновление…");
      } else if (stage === "downloading") {
        title = t("Скачиваю обновление… {percent}%", { percent });
      } else if (available && latest) {
        title = t("Доступно обновление GarnyDS {version}", { version: latest });
      }
      ui.updateBtn.title = title;
      ui.updateBtn.setAttribute("aria-label", title);
    }
    if (ui.updateDot) {
      ui.updateDot.classList.toggle("is-on", available);
    }

    const modalOpen = Boolean(ui.updateModal && !ui.updateModal.hidden);
    if (modalOpen) {
      if (ui.updateTitle) {
        // Заголовок зависит от повода: «доступно новое обновление» при
        // найденном релизе, иначе обычное название окна.
        ui.updateTitle.textContent = available
          ? t("Доступно новое обновление")
          : t("Обновление GarnyDS");
      }
      if (ui.updateLead) {
        if (available && latest && current) {
          ui.updateLead.textContent = t("Версия {from} → {to}: доступно обновление.", {
            from: current,
            to: latest,
          });
        } else if (stage === "checking" || (!checkedAt && stage !== "error")) {
          ui.updateLead.textContent = t("Проверяю новые версии…");
        } else if (current && latest) {
          ui.updateLead.textContent = t("Версия {version} — последняя.", {
            version: current,
          });
        } else if (current) {
          ui.updateLead.textContent = t("Текущая версия GarnyDS: {version}.", {
            version: current,
          });
        } else {
          ui.updateLead.textContent = t("Проверяю новые версии…");
        }
      }
      if (ui.updateProgress) {
        const active = stage === "downloading" || stage === "installing";
        ui.updateProgress.hidden = !active;
        if (ui.updateProgressFill) {
          ui.updateProgressFill.style.width = `${percent}%`;
        }
        if (ui.updateProgressText) {
          const downloaded = humanSize(info.downloaded);
          const total = humanSize(info.total);
          ui.updateProgressText.textContent = Number(info.total) > 0
            ? `${percent}% · ${downloaded} / ${total}`
            : `${percent}%`;
        }
      }
      if (ui.updateStateText) {
        const text = updateStageText(info);
        ui.updateStateText.textContent = text;
        ui.updateStateText.hidden = !text;
      }
      if (ui.updateNotes) {
        let notes = String(info.notes || "").trim();
        if (!notes) {
          notes = mode === "apk"
            ? t("Откройте страницу релизов и скачайте новую версию APK.")
            : t("Список изменений недоступен.");
        }
        ui.updateNotes.textContent = available ? notes : "";
        ui.updateNotes.hidden = !available;
      }
      if (ui.updateInstallBtn) {
        const apkMode = mode === "apk";
        const installable = available
          ? Boolean(apkMode ? info.apkUrl : info.installable !== false)
          : false;
        ui.updateInstallBtn.hidden = !installable;
        ui.updateInstallBtn.disabled = !available || busy;
        ui.updateInstallBtn.textContent = apkMode
          ? t("Скачать APK")
          : t("Скачать");
      }
      if (ui.updateCheckBtn) {
        ui.updateCheckBtn.disabled =
          stage === "checking" || stage === "downloading";
      }
      if (ui.updateReleaseLink) {
        const url = String(info.htmlUrl || "").trim();
        if (url) {
          ui.updateReleaseLink.href = url;
        }
      }
    }
    syncUpdatePolling();
    maybeAutoShowUpdate(info);
  }

  function updatePollNeeded() {
    // Браузерный гость не проверяет обновления: опрос не запускаем.
    if (state.guestView) {
      return false;
    }
    if (ui.updateModal && !ui.updateModal.hidden) {
      return true;
    }
    const stage = String(updateInfo().stage || "idle");
    return (
      stage === "checking" ||
      stage === "downloading" ||
      stage === "installing" ||
      stage === "ready"
    );
  }

  function syncUpdatePolling() {
    if (!updatePollNeeded()) {
      if (updateTimer) {
        window.clearInterval(updateTimer);
        updateTimer = null;
      }
      return;
    }
    if (updateTimer) {
      return;
    }
    updateTimer = window.setInterval(() => {
      if (!updatePollNeeded()) {
        syncUpdatePolling();
        return;
      }
      refreshUpdateStatus();
    }, UPDATE_POLL_MS);
  }

  async function updateRequest(action) {
    if (updateActionPending) {
      return null;
    }
    updateActionPending = true;
    try {
      const response = await fetch(`/api/update/${action}`, {
        method: action === "status" ? "GET" : "POST",
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      renderUpdate(data);
      return data;
    } catch (error) {
      const reason = (error && error.message) || "нет связи с сервером";
      renderUpdate(
        Object.assign({}, updateInfo(), { stage: "error", error: reason })
      );
      return null;
    } finally {
      updateActionPending = false;
    }
  }

  function refreshUpdateStatus() {
    return updateRequest("status");
  }

  function showUpdateModal() {
    if (!ui.updateModal) {
      return;
    }
    ui.updateModal.hidden = false;
    ui.updateModal.classList.add("is-visible");
    renderUpdate(updateInfo());
    if (ui.updateCloseBtn) {
      ui.updateCloseBtn.focus();
    }
    refreshUpdateStatus();
  }

  // Открытые окна и звонок, поверх которых новость об обновлении не показываем:
  // сначала человек заканчивает дело, окно всплывёт при следующей проверке.
  function updatePromptBlocked() {
    if (state.inCall) {
      return true;
    }
    if (ui.overlay && ui.overlay.classList.contains("is-visible")) {
      return true;
    }
    if (state.cinemaOpen || state.cinemaSolo) {
      return true;
    }
    const openModals = document.querySelectorAll(".guide-modal.is-visible");
    for (let index = 0; index < openModals.length; index += 1) {
      if (openModals[index] !== ui.updateModal) {
        return true;
      }
    }
    return false;
  }

  // Автопоказ при запуске: фоновая проверка нашла новую версию — сами
  // открываем окно «Доступно новое обновление». Один раз за запуск и не чаще
  // раза на версию: «Отложить» запоминает версию до следующего релиза.
  function maybeAutoShowUpdate(data) {
    const info = data && typeof data === "object" ? data : updateInfo();
    if (state.guestView || state.updateAutoShown) {
      return false;
    }
    const latest = String(info.latest || "").trim();
    const stage = String(info.stage || "idle").trim();
    if (!info.available || !latest) {
      return false;
    }
    if (String(info.mode || "none") === "none") {
      return false;
    }
    if (stage === "downloading" || stage === "installing" || stage === "error") {
      return false;
    }
    if (latest === updateDeferredVersion()) {
      return false;
    }
    if (document.hidden || updatePromptBlocked()) {
      return false;
    }
    if (!ui.updateModal || !ui.updateModal.hidden) {
      return false;
    }
    // Флаг ставится до показа: showUpdateModal сам перечитывает статус, и
    // повторный renderUpdate не должен открывать окно по кругу.
    state.updateAutoShown = true;
    showUpdateModal();
    return true;
  }

  function hideUpdateModal() {
    if (!ui.updateModal) {
      return;
    }
    const info = updateInfo();
    if (info.available && String(info.latest || "").trim()) {
      // Закрыл вручную: версия отложена до следующей — окно само больше не
      // всплывает, напомнит только новый релиз. Точка в шапке остаётся.
      deferUpdate(info.latest);
    }
    ui.updateModal.classList.remove("is-visible");
    ui.updateModal.hidden = true;
    syncUpdatePolling();
  }

  function openUpdateUrl(url) {
    const href = String(url || "").trim();
    if (!href) {
      return;
    }
    const api = desktopApi();
    if (api && typeof api.open_external === "function") {
      Promise.resolve(api.open_external(href)).catch(() => null);
      return;
    }
    // Браузерный режим: кликаем по готовой ссылке модалки.
    if (ui.updateReleaseLink) {
      ui.updateReleaseLink.href = href;
      ui.updateReleaseLink.click();
      return;
    }
    window.open(href, "_blank", "noopener");
  }

  async function installUpdate() {
    const info = updateInfo();
    if (String(info.mode || "") === "apk") {
      // Android: установщик внутри приложения недоступен — открываем APK.
      openUpdateUrl(info.apkUrl || info.htmlUrl);
      return;
    }
    if (ui.updateInstallBtn) {
      ui.updateInstallBtn.disabled = true;
    }
    const data = await updateRequest("install");
    if (data && data.action === "open" && data.url) {
      openUpdateUrl(data.url);
    }
    syncUpdatePolling();
  }

  function setupUpdate() {
    if (state.guestView) {
      // Браузерный гость: «Обновить» и окно обновлений ему не показываем.
      if (ui.updateBtn) {
        ui.updateBtn.hidden = true;
      }
      if (ui.updateModal) {
        ui.updateModal.hidden = true;
      }
    }
    if (ui.updateBtn) {
      ui.updateBtn.addEventListener("click", showUpdateModal);
    }
    if (ui.updateModal) {
      ui.updateModal.addEventListener("click", (event) => {
        if (event.target === ui.updateModal) {
          hideUpdateModal();
        }
      });
    }
    if (ui.updateCloseX) {
      ui.updateCloseX.addEventListener("click", hideUpdateModal);
    }
    if (ui.updateCloseBtn) {
      ui.updateCloseBtn.addEventListener("click", hideUpdateModal);
    }
    if (ui.updateInstallBtn) {
      ui.updateInstallBtn.addEventListener("click", installUpdate);
    }
    if (ui.updateCheckBtn) {
      ui.updateCheckBtn.addEventListener("click", () => {
        if (updateActionPending) {
          return;
        }
        renderUpdate(
          Object.assign({}, updateInfo(), { stage: "checking", error: "" })
        );
        updateRequest("check");
      });
    }
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") {
        return;
      }
      if (ui.updateModal && !ui.updateModal.hidden) {
        hideUpdateModal();
      }
    });
  }

  // --------------------------- Автопроброс UPnP ----------------------------- //
  function upnpActive(result) {
    const data = result || state.upnp || {};
    if (data && data.ok && data.whiteIp && data.publicIp) {
      return true;
    }
    const status = state.ipStatus || {};
    return status.kind === "white" && Boolean(status.ip) && status.mapped === true;
  }

  function upnpAddress() {
    const data = state.upnp || {};
    if (data.ok && data.whiteIp && data.publicIp) {
      return `${data.publicIp}:${externalPort()}`;
    }
    const status = state.ipStatus || {};
    if (status.kind === "white" && status.ip && status.mapped === true) {
      return `${status.ip}:${externalPort()}`;
    }
    return "";
  }

  const VIRTUAL_LAN_HINT_TEXT =
    "используйте любую программу для виртуальной локальной сети (или встроенный режим Виртуальная LAN)";

  function upnpStatusText(result) {
    const data = result || {};
    if (data.message) {
      return String(data.message);
    }
    if (data.ok) {
      return "Порт автоматически открыт (UPnP) — программы виртуальной сети не требуются";
    }
    if (data.tried) {
      return `Автопроброс недоступен — ${VIRTUAL_LAN_HINT_TEXT}`;
    }
    return "Проверяю UPnP…";
  }

  // Сообщения сервера приходят с адресом: на экране его быть не должно.
  function stripAddresses(text) {
    return String(text || "")
      .replace(/\((?:\d{1,3}\.){3}\d{1,3}\)/g, "")
      .replace(/(?:\d{1,3}\.){3}\d{1,3}/g, "адрес")
      .replace(/\s{2,}/g, " ")
      .replace(/\s+([,.;:])/g, "$1")
      .trim();
  }

  // Логотип-медвежонок в шапке показывает состояние сети: спит — идёт проверка
  // IP, проснулся — порт открыт, нейтральный — серый IP или виртуальная сеть.
  const BRAND_BEAR_IMAGES = {
    idle: "/static/bear_icon.png",
    pending: "/static/bear_sleep.png",
    ok: "/static/bear_awake.png",
  };
  let brandBearTarget = "";
  let brandBearTimer = 0;
  let brandBearPreloaded = false;

  function renderBrandBear(kind) {
    if (!brandBearPreloaded) {
      brandBearPreloaded = true;
      Object.keys(BRAND_BEAR_IMAGES).forEach((key) => {
        const preload = new window.Image();
        preload.src = BRAND_BEAR_IMAGES[key];
      });
    }
    const next = BRAND_BEAR_IMAGES[kind] ? kind : "idle";
    if (ui.brandLogo) {
      ui.brandLogo.dataset.state = next;
    }
    const image = ui.brandLogoImg;
    if (!image || brandBearTarget === next) {
      return;
    }
    brandBearTarget = next;
    const source = BRAND_BEAR_IMAGES[next];
    if (image.getAttribute("src") === source) {
      image.classList.remove("is-fading");
      return;
    }
    image.classList.add("is-fading");
    if (brandBearTimer) {
      window.clearTimeout(brandBearTimer);
    }
    brandBearTimer = window.setTimeout(() => {
      brandBearTimer = 0;
      image.setAttribute("src", source);
      image.classList.remove("is-fading");
    }, 140);
  }

  // Подсказка к плашке «перезагрузите роутер»: показываем не только совет, но
  // и настоящую причину — порт отвечает отказом или молчит вовсе.
  function upnpProbeNote(probe) {
    const info = probe || {};
    if (info.refused) {
      return "Порт отвечает отказом — правило проброса на роутере не работает.";
    }
    if (info.silent) {
      return (
        "Порт молчит — возможно, роутер без NAT Loopback: проверьте ссылку " +
        "с телефона по мобильному интернету."
      );
    }
    return "";
  }

  function upnpRebootHint(status, data, probe) {
    const parts = [];
    const message = String(
      (status && status.message) || (data && data.message) || ""
    ).trim();
    if (message) {
      parts.push(stripAddresses(message));
    }
    const note = upnpProbeNote(probe);
    if (note) {
      parts.push(note);
    }
    return (
      parts.join(" ") ||
      "Нужно перезагрузить роутер: белый IP есть, но порты не пускают друга"
    );
  }

  function setupUpnpRetry() {
    if (!ui.upnpRetryBtn) {
      return;
    }
    ui.upnpRetryBtn.addEventListener("click", () => {
      if (state.upnpPending) {
        return;
      }
      ui.upnpRetryBtn.disabled = true;
      openUpnp(false)
        .catch(() => {})
        .finally(() => {
          ui.upnpRetryBtn.disabled = false;
          updateUpnpUi();
        });
    });
  }

  function updateUpnpUi() {
    const data = state.upnp;
    const status = state.ipStatus || {};
    const statusKnown = Boolean(status.checked);
    const known = Boolean(data && data.tried) || statusKnown || Boolean(state.ipPending);
    const active = upnpActive(data);
    const grey = !active && status.kind === "grey";
    // Белый IP есть, но порты не пускают друга: совет один — перезагрузка.
    const reboot =
      String(status.kind || "") === "router-reboot" ||
      Boolean(data && data.routerStuck);
    const probe = (data && data.externalProbe) || status.externalProbe || {};
    if (ui.upnpPanel) {
      ui.upnpPanel.hidden = false;
      ui.upnpPanel.classList.toggle("is-ok", active && !reboot);
      ui.upnpPanel.classList.toggle("is-reboot", reboot);
      ui.upnpPanel.classList.toggle(
        "is-warn",
        !reboot && (grey || (!active && known && !state.ipPending))
      );
    }
    // Свёрнутая строка «Настройки сети и IP»: цветная точка и короткая подпись.
    if (ui.netAccDot) {
      ui.netAccDot.className =
        "net-acc-dot" + (active ? " ok" : !known || state.ipPending ? " pending" : " warn");
    }
    if (ui.netAccNote) {
      ui.netAccNote.textContent = active
        ? "порт открыт"
        : !known || state.ipPending
          ? "проверяю…"
          : grey
            ? "серый IP"
            : "локальная сеть";
    }
    if (ui.upnpDot) {
      ui.upnpDot.className =
        "upnp-dot" + (active ? " ok" : !known || state.ipPending ? " pending" : " warn");
    }
    if (ui.upnpHint) {
      const message = String(status.message || "").trim();
      if (state.ipPending) {
        ui.upnpHint.textContent = "Проверяю IP: роутер (UPnP) и STUN…";
      } else if (reboot) {
        ui.upnpHint.textContent = upnpRebootHint(status, data, probe);
      } else if (!active && known && !state.ipPending) {
        // Красный индикатор — комната из интернета сейчас не заработает:
        // предупреждаем об этом прямым текстом, детали уходят в подсказку.
        ui.upnpHint.textContent =
          "Внимание: при красном индикаторе создание комнаты из интернета сейчас работать не будет (порт закрыт или серый IP — друг не сможет подключиться)";
        ui.upnpHint.title = message
          ? stripAddresses(message)
          : data
            ? stripAddresses(upnpStatusText(data))
            : "";
      } else if (message) {
        ui.upnpHint.textContent = stripAddresses(message);
      } else if (data) {
        ui.upnpHint.textContent = stripAddresses(upnpStatusText(data));
      } else {
        ui.upnpHint.textContent = "UPnP: проверяю роутер…";
      }
    }
    if (ui.upnpPill) {
      // Статус UPnP нужен только ведущему: у гостя в комнате и в режиме
      // «только подключение» плашка полностью скрыта.
      const hostView = Boolean(state.isHost) || !state.inCall;
      ui.upnpPill.hidden = !known || Boolean(state.guestView) || !hostView;
      ui.upnpPill.classList.toggle("is-ok", active && !reboot);
      ui.upnpPill.classList.toggle("is-reboot", reboot);
      ui.upnpPill.classList.toggle("is-warn", !reboot && known && !active);
      ui.upnpPill.title = data ? stripAddresses(upnpStatusText(data)) : "";
    }
    if (ui.upnpPillText) {
      ui.upnpPillText.textContent = reboot
        ? "UPnP: перезагрузите роутер"
        : active
          ? "UPnP: порт открыт"
          : grey
            ? "UPnP: серый IP"
            : "UPnP: вирт. сеть";
    }
    if (ui.upnpRetryBtn) {
      // Кнопка появляется только вместе с советом перезагрузить роутер.
      ui.upnpRetryBtn.hidden = !reboot;
      ui.upnpRetryBtn.disabled = Boolean(state.upnpPending);
    }
    renderBrandBear(active ? "ok" : !known || state.ipPending ? "pending" : "idle");
    renderInviteLinksUi();
  }

  // Статус IP пишут несколько независимых запросов (стартовая проверка,
  // открытие портов, список STUN). Более старый ответ не должен затирать
  // свежий: иначе после успешного проброса снова появляется «порт не открыт».
  function applyIpStatus(next) {
    if (!next || typeof next !== "object") {
      return;
    }
    const prev = state.ipStatus;
    if (prev && Number(prev.checked || 0) > Number(next.checked || 0)) {
      return;
    }
    state.ipStatus = next;
  }

  async function openUpnp(silent) {
    if (state.upnpPending) {
      return state.upnpPending;
    }
    state.upnpPending = (async () => {
      try {
        const response = await fetch("/api/upnp/open", {
          method: "POST",
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        state.upnp = await response.json();
        if (state.upnp && state.upnp.ipStatus) {
          applyIpStatus(state.upnp.ipStatus);
        }
        if (state.upnp && state.upnp.hostStun) {
          state.stunHost = state.upnp.hostStun;
        }
        if (state.upnp && Array.isArray(state.upnp.iceServers) && state.upnp.iceServers.length) {
          applyServerIceServers(state.upnp.iceServers);
        } else {
          applyIceServers();
        }
      } catch (error) {
        state.upnp = {
          tried: true,
          ok: false,
          upnp: false,
          whiteIp: false,
          publicIp: "",
          ports: [],
          message: `Автопроброс недоступен (${error && error.message ? error.message : "нет связи с сервером"}) — ${VIRTUAL_LAN_HINT_TEXT}`,
        };
      } finally {
        state.upnpPending = null;
        updateUpnpUi();
        renderStunServers();
        renderAddressOptions();
        if (ui.hostHint) {
          ui.hostHint.textContent = upnpAddress()
            ? "Порт открыт на роутере — приглашение работает и из интернета."
            : "Приглашение работает в домашней сети; для интернета включите UPnP или виртуальную сеть.";
        }
      }
      if (silent) {
        return state.upnp;
      }
      if (state.upnp && state.upnp.ok && state.upnp.whiteIp) {
        showToast("Порт открыт через UPnP — приглашение работает из интернета");
      } else if (state.upnp && state.upnp.message) {
        showToast(stripAddresses(state.upnp.message));
      }
      return state.upnp;
    })();
    updateUpnpUi();
    return state.upnpPending;
  }

  async function closeUpnp() {
    if (!state.upnp) {
      return;
    }
    try {
      await fetch("/api/upnp/close", { method: "POST", cache: "no-store" });
    } catch (error) {
      /* сервер уже закрыт — правила удалит Python при выходе */
    }
    state.upnp = null;
    updateUpnpUi();
    renderAddressOptions();
  }

  // --------------------- Диагностика автопроброса -------------------------- //
  // Кнопка «Диагностика» проверяет роутер и возвращает готовый отчёт: его
  // можно скопировать и отправить в поддержку. Отчёт не содержит личных
  // данных — только локальные адреса, модель роутера и коды ошибок UPnP.
  function upnpReportText(report) {
    const data = report || {};
    const net = data.network || {};
    const lines = [];
    lines.push("GarnyDS — диагностика автопроброса портов");
    lines.push(`Версия: ${net.version || "—"}`);
    lines.push(`Порт комнаты: ${net.port || "—"}, порт файлов: ${net.sharePort || "—"}`);
    const ips = Array.isArray(data.localIps) && data.localIps.length
      ? data.localIps
      : Array.isArray(net.ips)
        ? net.ips
        : [];
    lines.push(`Адреса компьютера: ${ips.join(", ") || "нет"}`);
    if (data.verdict) {
      lines.push(`Вердикт: ${data.verdict}`);
    }
    if (data.advice) {
      lines.push(`Что делать: ${data.advice}`);
    }
    const gateways = Array.isArray(data.gateways) ? data.gateways : [];
    gateways.forEach((item, index) => {
      lines.push(
        `Шлюз ${index + 1}: ${item.name || item.host} — ${item.serviceType || "неизвестный сервис"}`
      );
      lines.push(`  адрес: ${item.controlUrl || item.host || "—"}`);
      lines.push(
        `  внешний IP: ${item.externalIp || "нет"}${item.cgNat ? " (CGNAT)" : ""}`
      );
      lines.push(`  правил в таблице: ${(item.mappings || []).length}`);
    });
    if (!gateways.length) {
      lines.push("Шлюз не найден: SSDP-поиск не дал ответов.");
    }
    const trial = data.trial || {};
    if (trial.executed) {
      lines.push(
        `Пробный проброс: ${trial.ok ? "работает" : "не удался"}` +
          (trial.variant ? ` (вариант ${trial.variant})` : "") +
          (trial.error ? `: ${trial.error}` : "")
      );
    }
    const natpmp = data.natpmp || {};
    if (natpmp.description || natpmp.error) {
      lines.push(`NAT-PMP/PCP: ${natpmp.description || natpmp.error}`);
    }
    if (data.cleanup && data.cleanup.count) {
      lines.push(`Удалено своих старых правил: ${data.cleanup.count}`);
    }
    if (data.tableFull) {
      lines.push(
        "Таблица проброса роутера переполнена — свои старые правила удалены, " +
          "остальные принадлежат другим программам."
      );
    }
    if (data.elapsed) {
      lines.push(`Время проверки: ${data.elapsed} c`);
    }
    return lines.join("\n");
  }

  function renderUpnpDiagnose(report) {
    const verdict = String((report && report.verdict) || "").trim();
    const advice = String((report && report.advice) || "").trim();
    if (ui.upnpHint && verdict) {
      ui.upnpHint.textContent = stripAddresses(verdict);
    }
    if (ui.upnpAdvice) {
      ui.upnpAdvice.hidden = !advice;
      ui.upnpAdvice.textContent = stripAddresses(advice);
    }
    if (ui.upnpPanel && report && typeof report.ok === "boolean") {
      ui.upnpPanel.classList.toggle("is-ok", Boolean(report.ok));
      ui.upnpPanel.classList.toggle("is-warn", !report.ok);
    }
    if (ui.netAccDot && report && typeof report.ok === "boolean") {
      ui.netAccDot.className = "net-acc-dot " + (report.ok ? "ok" : "warn");
    }
    if (ui.netAccNote && report && typeof report.ok === "boolean") {
      ui.netAccNote.textContent = report.ok ? "порт открыт" : "нужна проверка";
    }
  }

  async function diagnoseUpnp(options) {
    if (state.upnpDiagnosePending) {
      return state.upnpDiagnosePending;
    }
    const button = ui.upnpDiagnoseBtn;
    const label = button ? button.textContent : "";
    if (button) {
      button.disabled = true;
      button.textContent = "Проверяю…";
    }
    if (ui.upnpHint) {
      ui.upnpHint.textContent = "Диагностика автопроброса: проверяю роутер…";
    }
    if (ui.upnpAdvice) {
      ui.upnpAdvice.hidden = true;
    }
    state.upnpDiagnosePending = (async () => {
      let report = null;
      try {
        const response = await fetch("/api/upnp/diagnose", {
          method: "POST",
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        report = await response.json();
      } catch (error) {
        report = {
          ok: false,
          verdict: `Диагностика недоступна: ${
            error && error.message ? error.message : "нет связи с сервером"
          }`,
          advice: `Проверьте, что приложение запущено — ${VIRTUAL_LAN_HINT_TEXT}`,
        };
      } finally {
        state.upnpDiagnosePending = null;
        if (button) {
          button.disabled = false;
          button.textContent = label || "Диагностика";
        }
      }
      state.upnpDiagnose = report;
      renderUpnpDiagnose(report);
      const verdict = String((report && report.verdict) || "").trim();
      // Отчёт в буфер больше не копируется автоматически: в уведомлении
      // только короткий итог. Копирование доступно по Shift+клику.
      if (options && options.copyReport) {
        const copied = await copyText(upnpReportText(report));
        showToast(
          copied
            ? `${verdict || "Диагностика завершена"} — отчёт скопирован`
            : verdict || "Диагностика завершена"
        );
        return report;
      }
      showToast(
        report && report.ok
          ? "Проброс портов выполнен"
          : verdict || "Диагностика завершена"
      );
      return report;
    })();
    return state.upnpDiagnosePending;
  }

  // ----------------------- Сетевые серверы (STUN) -------------------------- //
  // Список активных STUN-серверов хранится в localStorage и в config.json
  // рядом с программой: при каждом запуске он подгружается и подставляется в
  // iceServers при создании RTCPeerConnection.
  function normalizeStunUrl(raw) {
    let text = String(raw == null ? "" : raw)
      .trim()
      .replace(/\s+/g, "");
    if (!text) {
      return "";
    }
    text = text.replace(/^(?:stuns?|turns?|turn):\/*/i, "").replace(/^[/:]+/, "");
    const match = /^([A-Za-z0-9](?:[A-Za-z0-9\-.]*[A-Za-z0-9])?)(?::(\d{1,5}))?$/.exec(
      text
    );
    if (!match) {
      return "";
    }
    const host = match[1].toLowerCase();
    const port = match[2] ? Number(match[2]) : 3478;
    if (!host || !Number.isInteger(port) || port < 1 || port > 65535) {
      return "";
    }
    return `stun:${host}:${port}`;
  }

  function readStoredStunServers() {
    try {
      const raw = window.localStorage.getItem(STUN_STORAGE_KEY);
      if (!raw) {
        return [];
      }
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) {
        return [];
      }
      const result = [];
      parsed.forEach((item) => {
        const url = normalizeStunUrl(item);
        if (url && !result.includes(url)) {
          result.push(url);
        }
      });
      return result;
    } catch (error) {
      return [];
    }
  }

  function storeStunServers(list) {
    try {
      window.localStorage.setItem(STUN_STORAGE_KEY, JSON.stringify(list || []));
    } catch (error) {
      /* приватный режим: список останется только в памяти */
    }
  }

  function applyIceServers() {
    const urls = [];
    const add = (value) => {
      const url = normalizeStunUrl(value);
      if (url && !urls.includes(url)) {
        urls.push(url);
      }
    };
    add((state.stunHost || {}).url || "");
    (state.stunServers || []).forEach(add);
    if (!urls.length) {
      DEFAULT_STUN_SERVERS.forEach(add);
    }
    RTC_CONFIG.iceServers = urls.length ? [{ urls }] : [];
    return urls;
  }

  // Список, присланный хостом в welcome (или сервером в /api/upnp/open).
  function applyServerIceServers(list) {
    const urls = [];
    (Array.isArray(list) ? list : []).forEach((item) => {
      const values = item && Array.isArray(item.urls) ? item.urls : [];
      values.forEach((url) => {
        const normalized = normalizeStunUrl(url);
        if (normalized && !urls.includes(normalized)) {
          urls.push(normalized);
        }
      });
    });
    if (urls.length) {
      RTC_CONFIG.iceServers = [{ urls }];
    }
    return urls;
  }

  function stunHostText() {
    const host = state.stunHost || {};
    if (host.running) {
      return "Встроенный STUN хоста запущен вместе с комнатой";
    }
    return "Встроенный STUN хоста запускается вместе с комнатой";
  }

  function renderStunServers() {
    const list = state.stunServers || [];
    if (ui.stunList) {
      ui.stunList.textContent = "";
      if (!list.length) {
        const empty = document.createElement("p");
        empty.className = "stun-empty";
        empty.textContent = "Список пуст — используется базовый пул серверов.";
        ui.stunList.appendChild(empty);
      }
      list.forEach((url) => {
        const chip = document.createElement("span");
        chip.className = "stun-chip";
        const label = document.createElement("code");
        label.textContent = url.replace(/^stun:/, "");
        label.title = url;
        const remove = document.createElement("button");
        remove.type = "button";
        remove.className = "stun-remove";
        remove.title = `Удалить ${url}`;
        remove.setAttribute("aria-label", `Удалить ${url}`);
        remove.textContent = "×";
        remove.addEventListener("click", () => removeStunServer(url));
        chip.appendChild(label);
        chip.appendChild(remove);
        ui.stunList.appendChild(chip);
      });
    }
    if (ui.stunCount) {
      ui.stunCount.textContent = `${list.length} из ${MAX_STUN_SERVERS}`;
    }
    if (ui.stunHost) {
      ui.stunHost.textContent = stunHostText();
      ui.stunHost.classList.toggle("is-ok", Boolean((state.stunHost || {}).running));
    }
  }

  async function pushStunServers() {
    try {
      const response = await fetch("/api/stun/servers", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        cache: "no-store",
        body: JSON.stringify({ servers: state.stunServers || [] }),
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && Array.isArray(data.servers) && data.servers.length) {
        const normalized = data.servers.map(normalizeStunUrl).filter(Boolean);
        if (normalized.length) {
          state.stunServers = normalized;
        }
      }
      if (data && data.host) {
        state.stunHost = data.host;
      }
      if (data && data.ipStatus && data.ipStatus.checked) {
        applyIpStatus(data.ipStatus);
      }
      if (data && Array.isArray(data.iceServers) && data.iceServers.length) {
        applyServerIceServers(data.iceServers);
      } else {
        applyIceServers();
      }
      renderStunServers();
      updateUpnpUi();
      return true;
    } catch (error) {
      applyIceServers();
      return false;
    }
  }

  async function commitStunServers(next, message) {
    state.stunServers = (next || []).map(normalizeStunUrl).filter(Boolean);
    storeStunServers(state.stunServers);
    applyIceServers();
    renderStunServers();
    const saved = await pushStunServers();
    if (!saved && ui.stunHint) {
      ui.stunHint.textContent =
        "Список сохранён в браузере, но локальный сервер недоступен — повторим при следующем запуске.";
    } else if (saved && ui.stunHint) {
      ui.stunHint.textContent = "Список сохранён: используется при определении IP и в iceServers.";
    }
    if (message) {
      showToast(message);
    }
    return saved;
  }

  function addStunServer() {
    if (!ui.stunInput) {
      return;
    }
    const url = normalizeStunUrl(ui.stunInput.value);
    if (!url) {
      if (ui.stunHint) {
        ui.stunHint.textContent = "Неверный адрес — пример: stun:stun.example.com:3478";
      }
      showToast("Введите STUN-сервер в формате stun:сервер:порт");
      ui.stunInput.focus();
      return;
    }
    if ((state.stunServers || []).includes(url)) {
      if (ui.stunHint) {
        ui.stunHint.textContent = `${url} уже есть в списке.`;
      }
      showToast("Этот STUN-сервер уже добавлен");
      ui.stunInput.select();
      return;
    }
    if ((state.stunServers || []).length >= MAX_STUN_SERVERS) {
      showToast(`Достигнут предел: ${MAX_STUN_SERVERS} серверов`);
      return;
    }
    ui.stunInput.value = "";
    commitStunServers(
      [...(state.stunServers || []), url],
      `STUN-сервер добавлен: ${url}`
    );
    checkIpStatus();
  }

  function removeStunServer(url) {
    if (!url) {
      return;
    }
    commitStunServers(
      (state.stunServers || []).filter((item) => item !== url),
      "STUN-сервер удалён"
    );
  }

  function resetStunServers() {
    if (ui.stunHint) {
      ui.stunHint.textContent = "Возвращён базовый пул серверов.";
    }
    commitStunServers([...DEFAULT_STUN_SERVERS], "Список STUN-серверов сброшен по умолчанию");
    checkIpStatus();
  }

  async function loadStunServers() {
    const stored = readStoredStunServers();
    state.stunServers = stored.length ? stored : [...DEFAULT_STUN_SERVERS];
    applyIceServers();
    renderStunServers();
    try {
      const response = await fetch("/api/stun/servers", { cache: "no-store" });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      if (data && Array.isArray(data.servers) && data.servers.length) {
        const fromServer = data.servers.map(normalizeStunUrl).filter(Boolean);
        if (fromServer.length) {
          state.stunServers = fromServer;
        }
      }
      if (data && data.host) {
        state.stunHost = data.host;
      }
      if (data && data.ipStatus && data.ipStatus.checked) {
        applyIpStatus(data.ipStatus);
      }
      if (data && Array.isArray(data.iceServers) && data.iceServers.length) {
        applyServerIceServers(data.iceServers);
      } else {
        applyIceServers();
      }
    } catch (error) {
      applyIceServers();
    }
    storeStunServers(state.stunServers);
    if (ui.stunHint) {
      ui.stunHint.textContent =
        "Список сохраняется автоматически и применяется при определении IP и в iceServers.";
    }
    renderStunServers();
    updateUpnpUi();
  }

  // Каскадное определение IP: роутер (UPnP) → пул STUN → «IP не определён».
  async function checkIpStatus() {
    if (state.ipPending) {
      return state.ipPending;
    }
    state.ipPending = (async () => {
      try {
        const response = await fetch("/api/ip/check", {
          method: "POST",
          cache: "no-store",
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        applyIpStatus(await response.json());
      } catch (error) {
        if (!state.ipStatus) {
          state.ipStatus = {
            ok: false,
            ip: "",
            kind: "",
            source: "none",
            message: IP_STATUS_UNKNOWN_TEXT,
            checked: Date.now() / 1000,
          };
        }
      } finally {
        state.ipPending = null;
      }
      try {
        const response = await fetch("/api/stun/servers", { cache: "no-store" });
        if (response.ok) {
          const data = await response.json();
          if (data && data.host) {
            state.stunHost = data.host;
          }
          if (data && data.ipStatus && data.ipStatus.checked) {
            applyIpStatus(data.ipStatus);
          }
        }
      } catch (error) {
        /* сервер недоступен — остаётся предыдущий статус */
      }
      applyIceServers();
      renderStunServers();
      updateUpnpUi();
      renderAddressOptions();
      return state.ipStatus;
    })();
    updateUpnpUi();
    return state.ipPending;
  }

  // Закрытие комнаты: встроенный STUN хоста останавливается, UDP-порт
  // освобождается (правила TCP на роутере остаются до выхода из программы).
  async function stopHostStun() {
    try {
      await fetch("/api/stun/host/stop", { method: "POST", cache: "no-store" });
    } catch (error) {
      /* сервер уже закрыт — модуль STUN остановится вместе с процессом */
    }
    state.stunHost = Object.assign({}, state.stunHost || {}, {
      running: false,
      url: "",
    });
    applyIceServers();
    renderStunServers();
  }

  // --------------------------- Приглашение в комнату ------------------------ //
  function serverPort() {
    return normalizePort(
      window.location.port,
      normalizePort((state.network || {}).port, DEFAULT_PORT)
    );
  }

  // Внешний порт комнаты: если порт сервера на роутере занят чужим правилом,
  // UPnP открывает резервный внешний порт — ссылка и код указывают на него.
  // Порт сервера при этом не меняется (гость проходит через проброс роутера).
  function externalPort() {
    const upnp = state.upnp || {};
    const raw = Number(upnp.roomExternalPort || 0);
    if (Number.isFinite(raw) && raw > 0 && raw < 65536) {
      return Math.floor(raw);
    }
    return serverPort();
  }

  // ------------------- Адреса IPv4/IPv6 в ссылках и кодах ------------------ //
  // IPv6-адрес в ссылке всегда в квадратных скобках: https://[2a02::1]:8000/,
  // иначе двоеточия адреса сливаются с разделителем порта.
  function isIpv6Host(value) {
    return String(value || "").trim().indexOf(":") >= 0;
  }

  function hostForUrl(host) {
    const text = String(host || "").trim();
    if (!text) {
      return "";
    }
    if (text.startsWith("[") && text.endsWith("]")) {
      return text;
    }
    return isIpv6Host(text) ? `[${text}]` : text;
  }

  function hostFromUrl(host) {
    const text = String(host || "").trim();
    if (text.startsWith("[") && text.endsWith("]")) {
      return text.slice(1, -1);
    }
    return text;
  }

  // Глобальный IPv6 хоста приходит из /api/network (параллельный слушатель).
  // В APK слушатель только IPv4, поэтому IPv6-ссылок и кнопок там нет.
  function ipv6Address() {
    if (state.androidShell) {
      return "";
    }
    const network = state.network || {};
    return String(network.ipv6 || "").trim();
  }

  function ipv6Available() {
    return Boolean(ipv6Address());
  }

  function ipv6Link() {
    const address = ipv6Address();
    if (!address) {
      return "";
    }
    const scheme = String((state.network || {}).scheme || "https");
    return `${scheme}://${hostForUrl(address)}:${serverPort()}/`;
  }

  // IPv4 «белый» адрес (порт открыт или открывается через UPnP).
  function whiteIpv4Address() {
    const external = upnpAddress();
    if (external) {
      return external;
    }
    const status = state.ipStatus || {};
    if (status.kind === "white" && status.ip) {
      return `${status.ip}:${externalPort()}`;
    }
    return "";
  }

  function localIpv4Address() {
    const network = state.network || {};
    const ips = Array.isArray(network.ips) ? network.ips : [];
    const selected = ui.ipSelect ? ui.ipSelect.value : "";
    return String(
      selected || network.primaryIp || ips[0] || window.location.hostname || ""
    ).trim();
  }

  // Основной адрес приглашения: белый IPv4, иначе IPv6 (при «сером» IPv4
  // прямое подключение по IPv6 работает без программ виртуальной сети),
  // иначе локальный IPv4. Явный выбор в списке сетей всегда в приоритете.
  function inviteAddress() {
    const external = whiteIpv4Address();
    if (external) {
      return external;
    }
    const ip = localIpv4Address();
    const ipv6 = ipv6Address();
    const status = state.ipStatus || {};
    const greyIpv4 = Boolean(ip) && status.kind === "grey" && !state.addressPinned;
    if (ipv6 && (greyIpv4 || !ip)) {
      return `${hostForUrl(ipv6)}:${serverPort()}`;
    }
    return ip ? `${ip}:${serverPort()}` : "";
  }

  // Схема ссылки приглашения: та же, что у сервера комнаты (/api/network →
  // scheme). В APK сертификата нет и сервер работает по http, иначе ссылка
  // из приглашения не открылась бы.
  function inviteScheme() {
    const scheme = String((state.network || {}).scheme || "").trim();
    if (scheme === "http" || scheme === "https") {
      return scheme;
    }
    return ownFileScheme();
  }

  // Ссылка на IPv4-адрес (локальный или внешний) — без IPv6.
  function inviteLinkV4() {
    const external = whiteIpv4Address();
    if (external) {
      return `${inviteScheme()}://${external}/`;
    }
    const ip = localIpv4Address();
    return ip ? `${inviteScheme()}://${hostForUrl(ip)}:${serverPort()}/` : "";
  }

  // Чистая ссылка для внешнего браузера: только адрес и порт, без данных хоста.
  function inviteLink() {
    const address = inviteAddress();
    if (!address) {
      return "";
    }
    return `${inviteScheme()}://${address}/`;
  }

  // Ссылки для приглашения: основная и резервная (IPv4 или IPv6).
  // Основная — по тому же адресу, что и код комнаты (inviteAddress):
  // белый IPv4 → IPv4, «серый» IPv4 с IPv6 → IPv6.
  function inviteLinks() {
    const ipv6 = ipv6Link();
    const primary = inviteLink();
    if (!ipv6) {
      return { primary, secondary: "", ipv6: "", primaryIpv6: false };
    }
    const primaryIpv6 = primary === ipv6;
    const secondary = primaryIpv6 ? inviteLinkV4() : ipv6;
    return { primary, secondary, ipv6, primaryIpv6 };
  }

  // Кнопки и ссылки приглашения: основная + резервная IPv6 (или IPv4).
  // Если глобального IPv6 нет, лишние кнопки не показываются вовсе —
  // поведение интерфейса остаётся прежним.
  function renderInviteLinksUi() {
    const links = inviteLinks();
    const status = state.ipStatus || {};
    const hasIpv6 = Boolean(links.ipv6);
    const grey = status.kind === "grey";
    const primaryIsV6 = Boolean(links.primaryIpv6);
    if (ui.copyLinkBtn) {
      ui.copyLinkBtn.hidden = false;
      ui.copyLinkBtn.disabled = !links.primary;
      if (ui.copyLinkLabel) {
        ui.copyLinkLabel.textContent = primaryIsV6
          ? "Скопировать ссылку (IPv6, для входа через браузер)"
          : "Скопировать ссылку (для входа друга через браузер)";
      }
    }
    if (ui.copyLinkV6Btn) {
      const showSecondary = Boolean(links.secondary);
      ui.copyLinkV6Btn.hidden = !showSecondary;
      if (showSecondary && ui.copyLinkV6Label) {
        ui.copyLinkV6Label.textContent = primaryIsV6
          ? "Скопировать ссылку (IPv4, для входа через браузер)"
          : "Скопировать ссылку (IPv6, для входа через браузер)";
      }
    }
    if (ui.ipv6Hint) {
      let hint = "";
      if (hasIpv6) {
        hint = grey
          ? "Белый IPv4 недоступен — используется прямое подключение по IPv6. Код комнаты и ссылка выданы для IPv6-адреса."
          : "Резервный канал IPv6: работает без UPnP, если у гостя есть IPv6.";
      } else if (grey) {
        hint =
          "IPv6 не обнаружен: остаётся виртуальная сеть или встроенная Виртуальная LAN.";
      }
      ui.ipv6Hint.textContent = hint;
      ui.ipv6Hint.hidden = !hint;
    }
    if (ui.inviteLinksBlock) {
      ui.inviteLinksBlock.hidden = !hasIpv6;
    }
    if (ui.inviteLinkPrimary) {
      ui.inviteLinkPrimary.value = links.primary || "";
    }
    if (ui.inviteLinkPrimaryCopy) {
      ui.inviteLinkPrimaryCopy.textContent = primaryIsV6
        ? "Копировать (IPv6)"
        : "Копировать (IPv4)";
      ui.inviteLinkPrimaryCopy.disabled = !links.primary;
    }
    if (ui.inviteLinkSecondaryRow) {
      ui.inviteLinkSecondaryRow.hidden = !links.secondary;
    }
    if (ui.inviteLinkSecondary) {
      ui.inviteLinkSecondary.value = links.secondary || "";
    }
    if (ui.inviteLinkSecondaryCopy) {
      ui.inviteLinkSecondaryCopy.textContent = primaryIsV6
        ? "Копировать (IPv4)"
        : "Копировать (IPv6)";
    }
    if (ui.inviteLinkHint) {
      ui.inviteLinkHint.textContent = hasIpv6
        ? "Ссылка содержит ваш IP-адрес — отправляйте её только тем, кому доверяете. Код комнаты скрывает адрес."
        : "";
    }
  }

  function inviteHintText() {
    const status = state.ipStatus || {};
    if (status.kind === "white" && status.ip && status.mapped !== true) {
      const notTried =
        status.attempted === false || Boolean(state.upnp && state.upnp.tried === false);
      if (notTried) {
        return "Код готов, а прямой порт откроется автоматически (UPnP) при создании комнаты.";
      }
      return "Внешний адрес есть, но порт не открыт (автопроброс не сработал). В домашней сети подключение работает сразу, из интернета — через виртуальную локальную сеть. Если порт не открывается, перезагрузите роутер и повторите проброс.";
    }
    if (upnpAddress()) {
      return "Порт открыт на роутере через UPnP — гость подключится из интернета без программ виртуальной сети.";
    }
    if (tunnelProxyIps().length) {
      return "Обнаружен сторонний туннель: приглашение и файлы используют физическую сеть. В программе виртуальной сети включите обход локальных сетей (Bypass LAN).";
    }
    return "Автопроброс недоступен (UPnP отключён или «серый» IP провайдера) — гость подключается через виртуальную локальную сеть (или встроенный режим Виртуальная LAN).";
  }

  function showInviteModal() {
    if (!ui.inviteModal) {
      return;
    }
    updateUpnpUi();
    if (ui.inviteHint) {
      ui.inviteHint.textContent = inviteHintText();
    }
    renderInviteLinksUi();
    renderRoomCode();
    roomCode(false).then(() => {
      renderRoomCode();
    });
    ui.inviteModal.hidden = false;
    ui.inviteModal.classList.add("is-visible");
    if (ui.inviteCodeCopy) {
      ui.inviteCodeCopy.focus();
    }
  }

  function hideInviteModal() {
    if (!ui.inviteModal) {
      return;
    }
    ui.inviteModal.classList.remove("is-visible");
    ui.inviteModal.hidden = true;
  }

  // ------------------------- Гайд для смартфона ------------------------------ //
  // Простая памятка без технических терминов: адреса, порты и UPnP человеку на
  // телефоне не нужны, всё сводится к коду комнаты.
  function guideVisible() {
    return Boolean(ui.guideModal && !ui.guideModal.hidden);
  }

  function showGuide() {
    if (!ui.guideModal) {
      return;
    }
    ui.guideModal.hidden = false;
    ui.guideModal.classList.add("is-visible");
    if (ui.guideCloseBtn) {
      ui.guideCloseBtn.focus();
    }
  }

  function hideGuide() {
    if (!ui.guideModal) {
      return;
    }
    ui.guideModal.classList.remove("is-visible");
    ui.guideModal.hidden = true;
  }

  function setupGuide() {
    if (ui.guideBtn) {
      ui.guideBtn.addEventListener("click", showGuide);
    }
    if (ui.guideCloseX) {
      ui.guideCloseX.addEventListener("click", hideGuide);
    }
    if (ui.guideCloseBtn) {
      ui.guideCloseBtn.addEventListener("click", hideGuide);
    }
    if (ui.guideStartBtn) {
      // Гайд закрывается, дальше обычный старт комнаты с проверками имени и прав.
      ui.guideStartBtn.addEventListener("click", () => {
        hideGuide();
        startCall({ mode: "host" });
      });
    }
    if (ui.guideModal) {
      ui.guideModal.addEventListener("click", (event) => {
        if (event.target === ui.guideModal) {
          hideGuide();
        }
      });
    }
  }

  // --------- Ссылка для браузера: предупреждение о раскрытии IP-адреса ------ //
  // kind = "primary" (основной канал) или "secondary" (резервный IPv6/IPv4).
  function browserWarnLink(kind) {
    const links = inviteLinks();
    if (kind === "secondary") {
      return String(links.secondary || links.primary || "");
    }
    return String(links.primary || "");
  }

  function showBrowserWarn(kind) {
    if (!ui.browserWarnModal) {
      return;
    }
    const mode = kind === "secondary" ? "secondary" : "primary";
    ui.browserWarnModal.dataset.kind = mode;
    ui.browserWarnModal.dataset.link = browserWarnLink(mode);
    if (ui.browserWarnForm) {
      ui.browserWarnForm.hidden = true;
    }
    if (ui.browserWarnUrl) {
      ui.browserWarnUrl.value = "";
    }
    if (ui.browserWarnHint) {
      ui.browserWarnHint.textContent = "";
    }
    if (ui.browserWarnContinue) {
      ui.browserWarnContinue.hidden = false;
    }
    if (ui.browserWarnCopy) {
      ui.browserWarnCopy.hidden = true;
    }
    if (ui.browserWarnOpen) {
      ui.browserWarnOpen.hidden = true;
    }
    ui.browserWarnModal.hidden = false;
    ui.browserWarnModal.classList.add("is-visible");
    if (ui.browserWarnContinue) {
      ui.browserWarnContinue.focus();
    } else if (ui.browserWarnCancel) {
      ui.browserWarnCancel.focus();
    }
  }

  function hideBrowserWarn() {
    if (!ui.browserWarnModal) {
      return;
    }
    ui.browserWarnModal.classList.remove("is-visible");
    ui.browserWarnModal.hidden = true;
    ui.browserWarnModal.dataset.link = "";
    ui.browserWarnModal.dataset.kind = "";
  }

  // Второй шаг: ссылку с адресом показываем только после явного согласия.
  function confirmBrowserWarn() {
    if (!ui.browserWarnModal) {
      return;
    }
    const kind = ui.browserWarnModal.dataset.kind || "primary";
    const link = String(ui.browserWarnModal.dataset.link || browserWarnLink(kind) || "");
    if (!link) {
      showToast("Адрес комнаты не определён — проверьте сетевые интерфейсы");
      return;
    }
    ui.browserWarnModal.dataset.link = link;
    if (ui.browserWarnForm) {
      ui.browserWarnForm.hidden = false;
    }
    if (ui.browserWarnUrl) {
      ui.browserWarnUrl.value = link;
      ui.browserWarnUrl.focus();
      ui.browserWarnUrl.select();
    }
    if (ui.browserWarnHint) {
      ui.browserWarnHint.textContent =
        "Отправляйте ссылку только тем, кому доверяете: адрес увидят все, кто её откроет.";
    }
    if (ui.browserWarnContinue) {
      ui.browserWarnContinue.hidden = true;
    }
    if (ui.browserWarnCopy) {
      ui.browserWarnCopy.hidden = false;
    }
    if (ui.browserWarnOpen) {
      ui.browserWarnOpen.hidden = false;
    }
  }

  async function copyBrowserLink() {
    const kind = (ui.browserWarnModal && ui.browserWarnModal.dataset.kind) || "primary";
    const link = String(
      (ui.browserWarnModal && ui.browserWarnModal.dataset.link) || browserWarnLink(kind) || ""
    );
    if (!link) {
      showToast("Ссылка ещё не готова — проверьте сетевые интерфейсы");
      return false;
    }
    const done = await copyText(link);
    showToast(done ? "Ссылка с вашим IP-адресом скопирована" : "Не удалось скопировать ссылку");
    return done;
  }

  async function copyInviteLink(button, label, defaultText, quiet, link) {
    const text = String(link || inviteLink() || "");
    if (!text) {
      showToast("Адрес комнаты не определён");
      return false;
    }
    const done = await copyText(text);
    if (done) {
      if (button && label) {
        markCopied(button, label, defaultText);
      }
      if (!quiet) {
        showToast("Ссылка с вашим IP-адресом скопирована");
      }
      return true;
    }
    showToast("Не удалось скопировать ссылку — выделите её вручную");
    return false;
  }

  // ------------------------------ Код комнаты ------------------------------- //
  // Код приглашения: адрес комнаты без открытого IP. Живёт один запуск —
  // сервер выпускает новый код после перезапуска программы.
  // IPv4-адрес даёт прежний код из 15 символов (совместимость), IPv6-адрес —
  // из 31 символа: 16 байт адреса в старый формат не укладываются.
  const ROOM_CODE_LENGTH = 15;
  const ROOM_CODE_LENGTH_V6 = 31;
  const ROOM_CODE_LENGTH_MAX = ROOM_CODE_LENGTH_V6;
  const ROOM_CODE_RE = /^[0-9A-Za-z]{15}$/;
  const ROOM_CODE_RE_V6 = /^[0-9A-Za-z]{31}$/;

  function isRoomCode(text) {
    const code = String(text || "").trim();
    return ROOM_CODE_RE.test(code) || ROOM_CODE_RE_V6.test(code);
  }

  // Код комнаты из вставленного текста: «Код комнаты: XXXX», ссылка
  // «https://host/?code=XXXX» или просто код. Сначала ищем код отдельным
  // словом, затем — хвост после последнего «=» или «/» (адрес ссылки),
  // и только потом чистим текст от лишних символов.
  function roomCodeFromText(raw) {
    const text = String(raw || "").trim();
    if (isRoomCode(text)) {
      return text;
    }
    const bounded = text.match(
      /(?<![0-9A-Za-z])[0-9A-Za-z]{15}(?:[0-9A-Za-z]{16})?(?![0-9A-Za-z])/
    );
    if (bounded && isRoomCode(bounded[0])) {
      return bounded[0];
    }
    const cut = Math.max(text.lastIndexOf("="), text.lastIndexOf("/"));
    if (cut >= 0) {
      const tail = text.slice(cut + 1).replace(/[^0-9A-Za-z]/g, "");
      if (isRoomCode(tail)) {
        return tail;
      }
    }
    return text.replace(/[^0-9A-Za-z]/g, "").slice(0, ROOM_CODE_LENGTH_MAX);
  }

  function cachedRoomCode() {
    return String(state.roomCode || "");
  }

  function renderRoomCode() {
    const code = cachedRoomCode();
    if (ui.roomCodeNote) {
      ui.roomCodeNote.hidden = !code;
    }
    if (ui.roomCodeValue) {
      ui.roomCodeValue.textContent = code || "—";
    }
    if (ui.inviteCode) {
      ui.inviteCode.value = code;
    }
  }

  async function roomCode(refresh) {
    const address = inviteAddress();
    if (!address) {
      return "";
    }
    const wantRefresh = Boolean(refresh) || address !== state.roomCodeAddress;
    const query = new URLSearchParams();
    query.set("address", address);
    if (wantRefresh) {
      query.set("refresh", "1");
    }
    try {
      const response = await fetch(`/api/room-code?${query.toString()}`, {
        cache: "no-store",
      });
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data = await response.json();
      const code = String((data && data.code) || "").trim();
      if (!isRoomCode(code)) {
        return "";
      }
      state.roomCode = code;
      state.roomCodeAddress = String((data && data.address) || address);
      renderRoomCode();
      return code;
    } catch (error) {
      return "";
    }
  }

  async function decodeRoomCode(text) {
    const code = String(text || "").trim();
    if (!isRoomCode(code)) {
      return null;
    }
    try {
      const response = await fetch(
        `/api/room-code/decode?code=${encodeURIComponent(code)}`,
        { cache: "no-store" }
      );
      if (!response.ok) {
        return null;
      }
      const data = await response.json();
      const ip = String((data && data.ip) || "").trim();
      const port = Number((data && data.port) || 0);
      if (!ip || !(port > 0)) {
        return null;
      }
      return { ip, port };
    } catch (error) {
      return null;
    }
  }

  async function copyRoomCode(button, label, defaultText, quiet) {
    let code = cachedRoomCode();
    if (!code || state.roomCodeAddress !== inviteAddress()) {
      code = await roomCode(true);
    }
    if (!code) {
      showToast("Код комнаты ещё не готов — повторите через секунду");
      return false;
    }
    const done = await copyText(code);
    if (done) {
      if (button && label) {
        markCopied(button, label, defaultText);
      }
      if (!quiet) {
        showToast(`Код комнаты скопирован: ${code}`);
      }
      return true;
    }
    showInviteModal();
    showToast(`Код комнаты: ${code}`);
    return false;
  }

  // Гость ввёл код: разворачиваем его в адрес и держим адрес в памяти.
  async function resolveJoinTarget() {
    const raw = ui.roomCodeInput ? ui.roomCodeInput.value.trim() : "";
    if (!isRoomCode(raw)) {
      return { handled: false, ok: false };
    }
    const decoded = await decodeRoomCode(raw);
    if (!decoded) {
      showToast("Код комнаты не распознан — проверьте, что скопировали его целиком");
      setJoinHint(
        `Код комнаты не распознан. Проверьте код (15 или ${ROOM_CODE_LENGTH_V6} символов) и попробуйте снова.`,
        true
      );
      if (ui.roomCodeInput) {
        ui.roomCodeInput.focus();
        ui.roomCodeInput.select();
      }
      return { handled: true, ok: false };
    }
    setJoinTarget(decoded);
    saveConfig({ last_code: raw });
    setJoinHint("Код распознан — нажмите «Подключиться».", false);
    return { handled: true, ok: true };
  }

  function openInviteInBrowser() {
    const link = inviteLink();
    if (!link) {
      showToast("Адрес комнаты не определён");
      return;
    }
    const api = desktopApi();
    if (api && typeof api.open_external === "function") {
      Promise.resolve(api.open_external(link)).catch(() => null);
      return;
    }
    const opened = window.open(link, "_blank", "noopener");
    if (!opened) {
      showToast("Разрешите всплывающие окна или скопируйте ссылку вручную");
    }
  }

  // ---------------------- Режим «Только подключение» ------------------------ //
  function canShareScreen() {
    return Boolean(navigator.mediaDevices && navigator.mediaDevices.getDisplayMedia);
  }

  // Адрес сервера, страница которого открыта в браузере гостя.
  function browserAddress() {
    // location.hostname у IPv6-ссылки приходит в квадратных скобках.
    const host = hostFromUrl(window.location.hostname);
    if (!host) {
      return null;
    }
    return { ip: host, port: normalizePort(window.location.port, DEFAULT_PORT) };
  }

  // Адрес из кода комнаты храним только в состоянии: на экране его нет.
  function setJoinTarget(target) {
    if (!target || !target.ip) {
      state.pendingJoin = null;
      return null;
    }
    const port = normalizePort(target.port, DEFAULT_PORT);
    state.pendingJoin = { ip: String(target.ip), port };
    state.joinIp = state.pendingJoin.ip;
    state.joinPort = port;
    return state.pendingJoin;
  }

  // Режим «Только подключение»: убираем всё, что относится к созданию комнаты.
  function setupGuestView() {
    if (ui.addrDetails) {
      ui.addrDetails.open = false;
    }
    if (ui.memoHint) {
      ui.memoHint.hidden = true;
    }
    if (ui.hostHint) {
      ui.hostHint.textContent = "";
    }
    if (ui.nameHint) {
      ui.nameHint.textContent = "Введите свой никнейм — его увидят участники комнаты.";
    }
    if (ui.browserLinkBtn) {
      // Гостю не нужна ссылка с адресом хоста: он подключается по коду.
      ui.browserLinkBtn.hidden = true;
    }
    if (ui.localNetInfo) {
      ui.localNetInfo.textContent = "Комната: подключение по ссылке";
    }
    if (ui.localStatusDot) {
      ui.localStatusDot.className = "status-dot ok";
    }
    // Гостю в браузере почта и обновления не нужны: кнопки «Почта»,
    // «Обновить» и «Искать приглашение», а также вход в комнату по почте
    // скрыты, модалки закрыты.
    const guestButtons = [
      ui.mailTopBtn,
      ui.updateBtn,
      ui.emailSearchHomeBtn,
      ui.emailInviteRoomBtn,
    ];
    guestButtons.forEach((button) => {
      if (button) {
        button.hidden = true;
      }
    });
    if (ui.emailSettingsModal) {
      ui.emailSettingsModal.hidden = true;
      ui.emailSettingsModal.classList.remove("is-visible");
    }
    if (ui.updateModal) {
      ui.updateModal.hidden = true;
      ui.updateModal.classList.remove("is-visible");
    }
  }

  // Гость открыл чистую ссылку https://<IP>:<ПОРТ>/ — адрес берём из браузера.
  // Ник и пароль остаются пустыми: их гость вводит сам на своём устройстве.
  function applyGuestLocation() {
    const address = browserAddress();
    if (!address) {
      return false;
    }
    setJoinTarget(address);
    state.allowSelf = true;
    state.inviteHandled = true;
    setJoinHint(
      "Вы открыли ссылку приглашения — адрес комнаты уже известен. Введите свой никнейм и пароль, если хост его задал.",
      false
    );
    if (ui.guestNote) {
      ui.guestNote.hidden = false;
      ui.guestNote.textContent =
        "Вы подключены по ссылке приглашения. Ваши имя и пароль сохраняются только на этом устройстве.";
    }
    clearInviteQuery();
    return true;
  }

  // В окне приложения поддерживаем и старый вид /?join=192.168.0.5:8000.
  function applyInviteLink() {
    if (state.guestView) {
      return applyGuestLocation();
    }
    let raw = "";
    try {
      raw = new URLSearchParams(window.location.search).get("join") || "";
    } catch (error) {
      raw = "";
    }
    const parsed = parseTarget(raw, DEFAULT_PORT);
    if (!parsed.ip) {
      return false;
    }
    setJoinTarget(parsed);
    state.allowSelf = true;
    state.inviteHandled = true;
    setJoinHint("Вас пригласили в комнату — нажмите «Подключиться».", false);
    clearInviteQuery();
    showToast("Приглашение принято — нажмите «Подключиться»");
    return true;
  }
  // ------------------------------- Устройства ------------------------------- //
  async function refreshCameras() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      return;
    }
    let devices = [];
    try {
      devices = await navigator.mediaDevices.enumerateDevices();
    } catch (error) {
      return;
    }
    const cameras = devices.filter((device) => device.kind === "videoinput");
    if (!ui.cameraSelect) {
      return;
    }
    const previous = state.cameraId || ui.cameraSelect.value;
    ui.cameraSelect.innerHTML = "";
    if (cameras.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "Камера не найдена";
      ui.cameraSelect.appendChild(option);
      return;
    }
    cameras.forEach((camera, index) => {
      const option = document.createElement("option");
      option.value = camera.deviceId;
      option.textContent = camera.label || `Камера ${index + 1}`;
      ui.cameraSelect.appendChild(option);
    });
    if (previous && cameras.some((camera) => camera.deviceId === previous)) {
      ui.cameraSelect.value = previous;
      state.cameraId = previous;
    } else {
      state.cameraId = cameras[0].deviceId;
      ui.cameraSelect.value = cameras[0].deviceId;
    }
  }

  function audioBase(noiseSuppression) {
    const base = {
      echoCancellation: true,
      noiseSuppression: Boolean(noiseSuppression),
      autoGainControl: true,
      channelCount: 1,
    };
    if (state.micId) {
      base.deviceId = { exact: state.micId };
    }
    return base;
  }

  function audioConstraints() {
    return audioBase(state.noiseMode === "basic");
  }

  async function getMicStream(noiseSuppression) {
    try {
      return await navigator.mediaDevices.getUserMedia({
        audio: audioBase(noiseSuppression),
      });
    } catch (error) {
      if (state.micId) {
        state.micId = "";
        if (ui.micSelect) {
          ui.micSelect.value = "";
        }
        return navigator.mediaDevices.getUserMedia({
          audio: audioBase(noiseSuppression),
        });
      }
      throw error;
    }
  }

  function micLabel() {
    if (ui.micSelect && ui.micSelect.selectedIndex >= 0) {
      const option = ui.micSelect.options[ui.micSelect.selectedIndex];
      if (option && option.textContent) {
        return option.textContent;
      }
    }
    return "выбран";
  }

  async function refreshMicrophones() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
      return;
    }
    let devices = [];
    try {
      devices = await navigator.mediaDevices.enumerateDevices();
    } catch (error) {
      return;
    }
    const microphones = devices.filter((device) => device.kind === "audioinput");
    if (!ui.micSelect) {
      return;
    }
    const previous = state.micId || ui.micSelect.value;
    ui.micSelect.innerHTML = "";
    if (microphones.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "Микрофон не найден";
      ui.micSelect.appendChild(option);
      return;
    }
    microphones.forEach((microphone, index) => {
      const option = document.createElement("option");
      option.value = microphone.deviceId;
      option.textContent = microphone.label || `Микрофон ${index + 1}`;
      ui.micSelect.appendChild(option);
    });
    if (previous && microphones.some((item) => item.deviceId === previous)) {
      ui.micSelect.value = previous;
      state.micId = previous;
    } else {
      state.micId = microphones[0].deviceId;
      ui.micSelect.value = microphones[0].deviceId;
    }
  }

  async function applyMicDevice(deviceId) {
    const next = String(deviceId || "");
    if (next === state.micId) {
      return;
    }
    state.micId = next;
    if (!state.inCall) {
      return;
    }
    const applied = await setNoiseMode(state.noiseMode, { silent: true });
    if (applied) {
      showToast(`Микрофон: ${micLabel()}`);
    }
  }

  async function switchToNextMic() {
    if (!ui.micSelect || ui.micSelect.options.length < 2) {
      showToast("Доступен один микрофон");
      return;
    }
    const total = ui.micSelect.options.length;
    const nextIndex = (ui.micSelect.selectedIndex + 1) % total;
    ui.micSelect.selectedIndex = nextIndex;
    await applyMicDevice(ui.micSelect.value);
  }

  function videoConstraints() {
    const video = {
      width: { ideal: 1280 },
      height: { ideal: 720 },
      frameRate: { ideal: 30, max: 30 },
    };
    if (state.cameraId) {
      video.deviceId = { exact: state.cameraId };
    } else if (state.cameraFacing) {
      // Направление задаётся только после смены камеры удержанием: на ПК
      // поведение по умолчанию не меняется.
      video.facingMode = { ideal: state.cameraFacing };
    }
    return video;
  }

  function showDeviceProblem(title, text) {
    if (!ui.overlay) {
      return;
    }
    if (ui.overlayTitle && title) {
      ui.overlayTitle.textContent = title;
    }
    if (ui.overlayText && text) {
      ui.overlayText.textContent = text;
    }
    ui.overlay.classList.add("is-visible");
  }

  function hideDeviceProblem() {
    if (ui.overlay) {
      ui.overlay.classList.remove("is-visible");
    }
  }

  // Режим шумодава применяется сразу после выдачи микрофона: getUserMedia
  // отдаёт «сырую» дорожку, и выбранный «Шумодав +» (RNNoise) включался
  // только при ручном нажатии кнопки. Теперь он ставится сам при входе.
  async function applyActiveNoiseMode() {
    if (!state.localStream || state.noiseMode === "basic") {
      updateNoiseButton();
      return state.noiseMode;
    }
    const rawTrack = state.localStream.getAudioTracks()[0];
    if (!rawTrack) {
      updateNoiseButton();
      return state.noiseMode;
    }
    try {
      // Отдельная оболочка сохраняет исходный трек для RNNoise после замены
      // трека в localStream. Повторно открывать микрофон при входе не нужно.
      const raw = new MediaStream([rawTrack]);
      const track = await startDenoise(raw, true);
      replaceLocalAudioTrack(track, true);
      // Мьют теперь управляется выходным треком и gain. Исходный трек
      // должен продолжать подавать звук в RNNoise после снятия мьюта.
      rawTrack.enabled = true;
      updateNoiseButton();
      showToast("Шумодав + включён автоматически");
      return "smart";
    } catch (error) {
      // При отказе RNNoise пробуем включить обработку браузера на том же треке.
      try {
        await rawTrack.applyConstraints(audioBase(true));
        state.noiseMode = "basic";
      } catch (fallbackError) {
        await setNoiseMode("basic", { silent: true, persist: false });
      }
      updateNoiseButton();
      if (state.noiseMode === "basic") {
        showToast("Умный шумодав недоступен — включено базовое шумоподавление");
      }
      return state.noiseMode;
    }
  }

  // Вход в комнату запрашивает ТОЛЬКО микрофон: видеотрек появляется строго по
  // нажатию кнопки камеры. Раньше видео просили сразу и тут же гасили трек —
  // на смартфоне и на компьютере кадр камеры мелькал в первые секунды.
  async function ensureMedia() {
    if (state.localStream && state.localStream.getTracks().length > 0) {
      return true;
    }
    try {
      const audioOnly = await navigator.mediaDevices.getUserMedia({
        audio: audioConstraints(),
        video: false,
      });
      attachLocalStream(audioOnly);
      await applyActiveNoiseMode();
      hideDeviceProblem();
      return true;
    } catch (error) {
      showDeviceProblem(
        "Доступ к микрофону",
        "Не удалось получить доступ к микрофону. Проверьте, что его не заняло другое приложение, и повторите попытку."
      );
      return false;
    }
  }

  function attachLocalStream(stream) {
    state.localStream = stream;
    const audioTrack = stream.getAudioTracks()[0];
    const videoTrack = stream.getVideoTracks()[0];
    const micEnabled = Boolean(audioTrack && audioTrack.enabled);
    // Сохраняем мьют, выставленный пользователем до смены устройства.
    state.micOn = state.micOn === false ? false : micEnabled;
    state.camOn = Boolean(videoTrack && videoTrack.enabled);
    if (ui.localVideo) {
      // Пока камеры нет, локальный тег остаётся пустым: на экране только аватарка.
      ui.localVideo.srcObject = videoTrack ? stream : null;
      ui.localVideo.classList.toggle("is-video-off", !videoTrack);
    }
    restartAnalyser("local", stream);
    applyMicMute(state.micOn);
  }

  // Зеркалим только фронтальную камеру: на телефоне задняя камера смотрит на
  // мир, и отражение превращает его в зеркальный — текст в кадре становится
  // нечитаемым. На ПК направление неизвестно, поэтому поведение прежнее.
  function localMirrored() {
    if (state.screenOn) {
      return false;
    }
    const track = state.localStream ? state.localStream.getVideoTracks()[0] : null;
    let facing = "";
    if (track && typeof track.getSettings === "function") {
      try {
        const settings = track.getSettings() || {};
        facing = settings.facingMode || "";
      } catch (error) {
        /* некоторые браузеры не отдают настройки трека */
      }
    }
    // Явный выбор игрока (удержание кнопки камеры) главнее настроек трека:
    // некоторые браузеры сообщают направление неточно.
    facing = state.cameraFacing || facing;
    return String(facing) !== "environment";
  }

  function updateLocalCard() {
    if (!ui.localCard) {
      return;
    }
    ui.localCard.classList.toggle("cam-off", !state.camOn);
    if (ui.localMutedBadge) {
      ui.localMutedBadge.classList.toggle("is-visible", !state.micOn);
    }
    if (ui.micBtn) {
      ui.micBtn.classList.toggle("is-off", !state.micOn);
      ui.micBtn.title = state.micOn
        ? "Выключить микрофон (M)"
        : "Включить микрофон (M)";
    }
    if (ui.micCaption) {
      ui.micCaption.textContent = state.micOn ? "Микрофон" : "Вкл. микро";
    }
    if (ui.camBtn) {
      ui.camBtn.classList.toggle("is-off", !state.camOn);
      ui.camBtn.classList.toggle("is-on-screen", state.screenOn);
      ui.camBtn.title = state.camOn
        ? "Выключить камеру (V) · удерживайте кнопку камеры для переключения между фронтальной и задней"
        : "Включить камеру (V) · удерживайте кнопку камеры для переключения между фронтальной и задней";
    }
    if (ui.camCaption) {
      ui.camCaption.textContent = state.screenOn
        ? "Экран"
        : state.camOn
        ? "Камера"
        : "Вкл. камеру";
    }
    if (ui.localCard) {
      ui.localCard.classList.toggle("is-screen", state.screenOn);
    }
    if (ui.localVideo) {
      ui.localVideo.classList.toggle("mirrored", localMirrored());
      // Демонстрация экрана ведёт свой поток: её тег не трогаем.
      const screenOn = Boolean(state.screenOn);
      const hasVideoTrack = screenOn
        ? Boolean(
            state.screenStream && state.screenStream.getVideoTracks().length > 0
          )
        : Boolean(
            state.localStream && state.localStream.getVideoTracks().length > 0
          );
      const showVideo = Boolean(state.camOn) || screenOn;
      if (!showVideo || !hasVideoTrack) {
        // Камера выключена — кадра нет вообще: видна только аватарка участника.
        ui.localVideo.srcObject = null;
      } else if (!screenOn && ui.localVideo.srcObject !== state.localStream) {
        ui.localVideo.srcObject = state.localStream;
      }
      ui.localVideo.classList.toggle("is-video-off", !showVideo || !hasVideoTrack);
    }
    if (ui.localHint) {
      const micPart = state.micOn ? "Микрофон включён" : "Микрофон выключен";
      const videoPart = state.screenOn
        ? "идёт демонстрация экрана"
        : state.camOn
        ? "камера включена"
        : "камера выключена";
      ui.localHint.textContent = `${micPart}, ${videoPart}`;
    }
  }

  function sendMediaState() {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      return;
    }
    state.ws.send(
      JSON.stringify({
        type: "media-state",
        cam: state.camOn,
        mic: state.micOn,
        screen: state.screenOn,
        // id потока экрана: по нему вошедший участник отличает демонстрацию
        // от камеры, даже если медиа придёт раньше этого сообщения.
        screenId:
          state.screenOn && state.screenStream ? state.screenStream.id : "",
        screenAudio: Boolean(
          state.screenOn &&
            state.screenAudioTrack &&
            state.screenAudioTrack.readyState === "live"
        ),
        name: state.name,
      })
    );
  }

  function ensureMicSender(peer) {
    if (!peer || !peer.pc) {
      return null;
    }
    if (peer.micSender) {
      return peer.micSender;
    }
    const sender = peer.pc
      .getSenders()
      .find(
        (item) =>
          item !== peer.screenAudioSender &&
          item.track &&
          item.track.kind === "audio"
      );
    if (sender) {
      peer.micSender = sender;
    }
    return peer.micSender;
  }

  // Мьют микрофона: гасим и трек, и гейт шумодава, и сам сендер.
  // replaceTrack(null) гарантирует тишину у собеседника без ренегоциации —
  // одного track.enabled для WebAudio-цепочек (шумодав) недостаточно.
  function applyMicMute(enabled) {
    const on = enabled !== false;
    state.micOn = on;
    const track = micTrackOfLocal();
    if (track) {
      try {
        track.enabled = on;
      } catch (error) {
        /* трек уже закрыт */
      }
    }
    if (state.denoise && state.denoise.gain) {
      try {
        state.denoise.gain.gain.value = on ? 1 : 0;
      } catch (error) {
        /* узел уже отключён */
      }
    }
    for (const peer of peerList()) {
      const sender = ensureMicSender(peer);
      if (!sender) {
        continue;
      }
      const target = on ? track : null;
      if (sender.track === target) {
        continue;
      }
      try {
        sender.replaceTrack(target).catch(() => {});
      } catch (error) {
        /* соединение уже закрыто */
      }
    }
    updateLocalCard();
  }

  function toggleMic() {
    const track = micTrackOfLocal();
    if (!track) {
      showToast("Микрофон недоступен");
      return;
    }
    applyMicMute(!state.micOn);
    sendMediaState();
  }

  function toggleCam() {
    if (state.screenOn) {
      showToast("Сначала остановите демонстрацию экрана");
      return;
    }
    const videoTrack = state.localStream
      ? state.localStream.getVideoTracks()[0]
      : null;
    if (!videoTrack) {
      enableCameraTrack();
      return;
    }
    videoTrack.enabled = !videoTrack.enabled;
    state.camOn = videoTrack.enabled;
    updateLocalCard();
    sendMediaState();
  }

  async function attachOutgoingTrack(kind, track) {
    const tasks = [];
    let needsOffer = false;
    for (const peer of peerList()) {
      const sender = peer.pc
        .getSenders()
        .find((item) => item.track && item.track.kind === kind);
      if (sender) {
        tasks.push(sender.replaceTrack(track || null).catch(() => {}));
      } else if (track) {
        try {
          peer.pc.addTrack(track, state.localStream || new MediaStream([track]));
          needsOffer = true;
        } catch (error) {
          /* соединение уже закрыто */
        }
      }
    }
    await Promise.all(tasks);
    if (needsOffer) {
      peerList().forEach((peer) => {
        if (peer.pc.signalingState === "stable") {
          sendOffer(peer);
        }
      });
    }
  }

  async function enableCameraTrack() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Камера недоступна");
      return null;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: videoConstraints(),
      });
    } catch (error) {
      showToast("Не удалось получить доступ к камере");
      return null;
    }
    const track = stream.getVideoTracks()[0];
    if (!track) {
      showToast("Камера недоступна");
      return null;
    }
    track.enabled = true;
    if (state.localStream) {
      state.localStream.addTrack(track);
    } else {
      state.localStream = new MediaStream([track]);
    }
    if (ui.localVideo) {
      // Камеру включили вручную — показываем кадр и снимаем заглушку.
      ui.localVideo.classList.remove("is-video-off");
      ui.localVideo.srcObject = state.localStream;
    }
    await attachOutgoingTrack("video", track);
    state.cameraTrack = track;
    state.camOn = true;
    updateLocalCard();
    sendMediaState();
    // Первое включение камеры даёт разрешение: названия устройств в списке
    // становятся настоящими (до разрешения браузер отдаёт пустые label).
    await refreshCameras();
    showToast("Камера включена");
    return track;
  }

  // Замена видеотрека без ренегоциации. options.enable — включён ли новый трек,
  // options.doneText / options.failText — тексты уведомлений.
  async function replaceVideoTrack(options) {
    const opts = options || {};
    if (!navigator.mediaDevices) {
      return null;
    }
    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        video: videoConstraints(),
      });
    } catch (error) {
      showToast(opts.failText || "Не удалось переключить камеру");
      return null;
    }
    const newTrack = stream.getVideoTracks()[0];
    if (!newTrack) {
      return null;
    }
    newTrack.enabled =
      opts.enable === undefined
        ? state.camOn && !state.screenOn
        : opts.enable !== false;
    const oldTrack = state.localStream
      ? state.localStream.getVideoTracks()[0]
      : null;
    if (state.localStream) {
      if (oldTrack) {
        state.localStream.removeTrack(oldTrack);
      }
      state.localStream.addTrack(newTrack);
    } else {
      state.localStream = new MediaStream([newTrack]);
    }
    if (ui.localVideo && !state.screenOn) {
      ui.localVideo.srcObject = state.localStream;
    }
    if (state.screenOn) {
      state.cameraTrack = newTrack;
    } else {
      await attachOutgoingTrack("video", newTrack);
      state.cameraTrack = newTrack;
    }
    if (oldTrack) {
      oldTrack.stop();
    }
    state.camOn = newTrack.enabled;
    updateLocalCard();
    showToast(opts.doneText || "Камера переключена");
    return newTrack;
  }

  async function switchToNextCamera() {
    if (!ui.cameraSelect || ui.cameraSelect.options.length < 2) {
      showToast("Доступна одна камера");
      return;
    }
    const total = ui.cameraSelect.options.length;
    const nextIndex = (ui.cameraSelect.selectedIndex + 1) % total;
    ui.cameraSelect.selectedIndex = nextIndex;
    state.cameraId = ui.cameraSelect.value;
    await replaceVideoTrack();
  }

  // Смена направления камеры на телефоне (фронтальная ↔ задняя). Вызывается
  // удержанием кнопки камеры: короткий тап по-прежнему включает/выключает её.
  async function switchCameraFacing() {
    if (state.screenOn) {
      showToast("Сначала остановите демонстрацию экрана");
      return false;
    }
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showToast("Камера недоступна");
      return false;
    }
    const next = state.cameraFacing === "environment" ? "user" : "environment";
    const previousFacing = state.cameraFacing;
    const previousId = state.cameraId;
    state.cameraFacing = next;
    state.cameraId = "";
    if (ui.cameraSelect) {
      ui.cameraSelect.value = "";
    }
    const text = next === "environment" ? "Камера: задняя" : "Камера: фронтальная";
    if (typeof navigator.vibrate === "function") {
      try {
        navigator.vibrate(40);
      } catch (error) {
        /* вибрация не критична */
      }
    }
    const hasVideo = Boolean(
      state.localStream && state.localStream.getVideoTracks().length
    );
    let track = null;
    if (hasVideo) {
      track = await replaceVideoTrack({ enable: true, doneText: text });
    } else {
      track = await enableCameraTrack();
      if (track) {
        showToast(text);
      }
    }
    if (!track) {
      // Направление откатываем: следующее удержание попробует то же самое.
      state.cameraFacing = previousFacing;
      state.cameraId = previousId;
      if (ui.cameraSelect) {
        ui.cameraSelect.value = previousId || "";
      }
      return false;
    }
    updateLocalCard();
    return true;
  }

  // Долгое нажатие на кнопке камеры (570 мс) меняет камеру. После срабатывания
  // следующий click подавляется, иначе камера тут же выключилась бы.
  function bindCameraHold() {
    const btn = ui.camBtn;
    if (!btn) {
      return;
    }
    const HOLD_MS = 570;
    const MOVE_PX = 12;
    let timer = 0;
    let startX = 0;
    let startY = 0;
    let pressing = false;
    let suppressClick = false;

    const clearTimer = () => {
      if (timer) {
        clearTimeout(timer);
        timer = 0;
      }
    };

    const begin = (x, y) => {
      clearTimer();
      suppressClick = false;
      startX = x;
      startY = y;
      timer = window.setTimeout(() => {
        timer = 0;
        suppressClick = true;
        switchCameraFacing();
      }, HOLD_MS);
    };

    const stop = (moved) => {
      pressing = false;
      if (timer) {
        clearTimer();
        if (moved) {
          suppressClick = true;
        }
      }
    };

    btn.addEventListener("pointerdown", (event) => {
      if (event.pointerType === "mouse" && event.button !== 0) {
        return;
      }
      pressing = true;
      begin(event.clientX, event.clientY);
    });

    btn.addEventListener("pointermove", (event) => {
      if (!pressing || !timer) {
        return;
      }
      const moved =
        Math.abs(event.clientX - startX) > MOVE_PX ||
        Math.abs(event.clientY - startY) > MOVE_PX;
      if (moved) {
        stop(true);
      }
    });

    btn.addEventListener("pointerup", () => {
      stop(false);
    });
    btn.addEventListener("pointercancel", () => {
      stop(false);
    });
    btn.addEventListener("pointerleave", () => {
      stop(false);
    });

    btn.addEventListener("contextmenu", (event) => {
      event.preventDefault();
    });

    // Старые WebView без Pointer Events: дублируем долгое нажатие касаниями.
    if (!window.PointerEvent) {
      btn.addEventListener(
        "touchstart",
        (event) => {
          const touch = event.touches && event.touches[0];
          if (!touch) {
            return;
          }
          pressing = true;
          begin(touch.clientX, touch.clientY);
        },
        { passive: true }
      );
      btn.addEventListener(
        "touchend",
        () => {
          stop(false);
        },
        { passive: true }
      );
      btn.addEventListener(
        "touchcancel",
        () => {
          stop(false);
        },
        { passive: true }
      );
    }

    btn.addEventListener(
      "click",
      (event) => {
        if (suppressClick) {
          suppressClick = false;
          event.preventDefault();
          event.stopImmediatePropagation();
          return;
        }
        toggleCam();
      },
      true
    );
  }
  // ---------------------------- Шумоподавление ----------------------------- //
  async function ensureAudioContext() {
    const ctx = createAudioContext();
    if (ctx && ctx.state === "suspended") {
      try {
        await ctx.resume();
      } catch (error) {
        /* контекст останется прежним */
      }
    }
    return ctx;
  }

  function createAudioContext() {
    if (state.audioContext) {
      return state.audioContext;
    }
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) {
      return null;
    }
    try {
      state.audioContext = new Ctor({ sampleRate: 48000 });
    } catch (error) {
      try {
        state.audioContext = new Ctor();
      } catch (innerError) {
        state.audioContext = null;
      }
    }
    return state.audioContext;
  }

  // ------------------ Звук уведомления о новом участнике ------------------- //
  // Короткий двухтоновый сигнал генерируется на WebAudio: не нужен звуковой
  // файл (сборка не растёт), сигнал не попадает в микрофон и не зависит от
  // шумоподавления — для него отдельный контекст.
  function notifySoundEnabled() {
    try {
      return window.localStorage.getItem(NOTIFY_SOUND_KEY) !== "off";
    } catch (error) {
      return true;
    }
  }

  function updateNotifySoundButton() {
    if (!ui.chatSoundBtn) {
      return;
    }
    const enabled = notifySoundEnabled();
    ui.chatSoundBtn.classList.toggle("is-on", enabled);
    ui.chatSoundBtn.classList.toggle("is-off", !enabled);
    ui.chatSoundBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
    ui.chatSoundBtn.title = enabled
      ? "Звук уведомлений о новых участниках включён (нажмите, чтобы выключить)"
      : "Звук уведомлений выключен (нажмите, чтобы включить)";
  }

  function toggleNotifySound() {
    const enabled = notifySoundEnabled();
    try {
      window.localStorage.setItem(NOTIFY_SOUND_KEY, enabled ? "off" : "on");
    } catch (error) {
      /* приватный режим: настройка живёт до перезапуска */
    }
    updateNotifySoundButton();
    showToast(enabled ? "Звук уведомлений выключен" : "Звук уведомлений включён");
    if (!enabled) {
      playJoinSound();
    }
  }

  function notifyAudioContext() {
    if (state.notifyAudio) {
      return state.notifyAudio;
    }
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) {
      return null;
    }
    try {
      state.notifyAudio = new Ctor();
    } catch (error) {
      state.notifyAudio = null;
    }
    return state.notifyAudio;
  }

  function unlockNotifySound() {
    const ctx = notifyAudioContext();
    if (ctx && ctx.state === "suspended") {
      ctx.resume().catch(() => {
        /* браузер разрешит звук после следующего действия пользователя */
      });
    }
  }

  function playJoinSound() {
    if (!notifySoundEnabled() || state.perf.active) {
      return;
    }
    const ctx = notifyAudioContext();
    if (!ctx) {
      return;
    }
    const play = () => {
      const start = ctx.currentTime + 0.01;
      [660, 990].forEach((frequency, index) => {
        const oscillator = ctx.createOscillator();
        const gain = ctx.createGain();
        oscillator.type = "sine";
        oscillator.frequency.value = frequency;
        const begin = start + index * 0.085;
        gain.gain.setValueAtTime(0.0001, begin);
        gain.gain.exponentialRampToValueAtTime(0.07, begin + 0.015);
        gain.gain.exponentialRampToValueAtTime(0.0001, begin + 0.13);
        oscillator.connect(gain);
        gain.connect(ctx.destination);
        oscillator.start(begin);
        oscillator.stop(begin + 0.15);
      });
    };
    if (ctx.state === "suspended") {
      ctx.resume().then(play).catch(() => {
        /* звук появится после первого действия пользователя */
      });
    } else {
      play();
    }
  }

  // Тихий сигнал о новом сообщении в свёрнутом чате: два коротких тона ниже
  // сигнала подключения, чтобы события не путались.
  function playChatSound() {
    if (!notifySoundEnabled() || state.perf.active) {
      return;
    }
    const ctx = notifyAudioContext();
    if (!ctx) {
      return;
    }
    const play = () => {
      const start = ctx.currentTime + 0.01;
      [520, 700].forEach((frequency, index) => {
        const oscillator = ctx.createOscillator();
        const gain = ctx.createGain();
        oscillator.type = "triangle";
        oscillator.frequency.value = frequency;
        const begin = start + index * 0.07;
        gain.gain.setValueAtTime(0.0001, begin);
        gain.gain.exponentialRampToValueAtTime(0.045, begin + 0.012);
        gain.gain.exponentialRampToValueAtTime(0.0001, begin + 0.1);
        oscillator.connect(gain);
        gain.connect(ctx.destination);
        oscillator.start(begin);
        oscillator.stop(begin + 0.12);
      });
    };
    if (ctx.state === "suspended") {
      ctx.resume().then(play).catch(() => {
        /* звук появится после первого действия пользователя */
      });
    } else {
      play();
    }
  }

  // --------------------------- Звуки игровых столов -------------------------- //
  // Шелест карт, стук фигур, броски кубиков и щелчки генерируются на WebAudio:
  // звуковые файлы не нужны, сборка не растёт, сигнал не попадает в микрофон
  // (поэтому у игр отдельный контекст).
  function gameSoundEnabled() {
    try {
      return window.localStorage.getItem(GAME_SOUND_KEY) !== "off";
    } catch (error) {
      return true;
    }
  }

  function updateGameSoundButton() {
    if (!ui.gamesSoundBtn) {
      return;
    }
    const enabled = gameSoundEnabled();
    ui.gamesSoundBtn.classList.toggle("is-on", enabled);
    ui.gamesSoundBtn.classList.toggle("is-off", !enabled);
    ui.gamesSoundBtn.setAttribute("aria-pressed", enabled ? "true" : "false");
    const use = ui.gamesSoundBtn.querySelector("use");
    if (use) {
      use.setAttribute("href", enabled ? "#i-volume" : "#i-volume-off");
    }
    ui.gamesSoundBtn.title = enabled
      ? "Звуки игр включены (нажмите, чтобы выключить)"
      : "Звуки игр выключены (нажмите, чтобы включить)";
  }

  function toggleGameSound() {
    const enabled = gameSoundEnabled();
    try {
      window.localStorage.setItem(GAME_SOUND_KEY, enabled ? "off" : "on");
    } catch (error) {
      /* приватный режим: настройка живёт до перезапуска */
    }
    updateGameSoundButton();
    showToast(enabled ? "Звуки игр выключены" : "Звуки игр включены");
    if (!enabled) {
      playGameSound("card", "cvetosbros", 0);
    }
  }

  function gameAudioContext() {
    if (state.gameAudio) {
      return state.gameAudio;
    }
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) {
      return null;
    }
    try {
      state.gameAudio = new Ctor();
    } catch (error) {
      state.gameAudio = null;
    }
    return state.gameAudio;
  }

  function gameNoiseBuffer(ctx) {
    if (state.gameNoise && state.gameNoise.ctx === ctx) {
      return state.gameNoise.buffer;
    }
    const length = Math.max(1, Math.floor(ctx.sampleRate * 0.5));
    const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let index = 0; index < length; index += 1) {
      data[index] = Math.random() * 2 - 1;
    }
    state.gameNoise = { ctx: ctx, buffer: buffer };
    return buffer;
  }

  // Общая шина игровых звуков: усиление и компрессор. Компрессор не даёт
  // сумме слоёв (шелест + удар + отклик) уйти в клиппинг, поэтому звук можно
  // держать громким без хрипа.
  function gameBus(ctx) {
    if (state.gameBus && state.gameBus.ctx === ctx) {
      return state.gameBus.input;
    }
    const master = ctx.createGain();
    master.gain.value = 2.1;
    master.connect(ctx.destination);
    let input = master;
    if (typeof ctx.createDynamicsCompressor === "function") {
      const compressor = ctx.createDynamicsCompressor();
      compressor.threshold.value = -12;
      compressor.knee.value = 8;
      compressor.ratio.value = 6;
      compressor.attack.value = 0.003;
      compressor.release.value = 0.2;
      compressor.connect(master);
      input = compressor;
    }
    state.gameBus = { ctx: ctx, input: input, master: master };
    return input;
  }

  // Каждый звук уходит в шину через панораму: удар чуть левее или правее —
  // так серия ходов не сливается в один механический щелчок.
  function gameOutput(ctx, pan) {
    const bus = gameBus(ctx);
    if (pan && typeof ctx.createStereoPanner === "function") {
      const panner = ctx.createStereoPanner();
      panner.pan.value = Math.max(-1, Math.min(1, pan));
      panner.connect(bus);
      return panner;
    }
    return bus;
  }

  function gameRand(min, max) {
    return min + Math.random() * (max - min);
  }

  function gameTone(ctx, start, frequency, duration, type, volume, options) {
    const opts = options || {};
    const oscillator = ctx.createOscillator();
    const gain = ctx.createGain();
    oscillator.type = type || "triangle";
    oscillator.frequency.setValueAtTime(frequency, start);
    if (opts.glide) {
      oscillator.frequency.exponentialRampToValueAtTime(Math.max(20, opts.glide), start + duration);
    }
    if (opts.detune) {
      oscillator.detune.value = opts.detune;
    }
    const peak = typeof volume === "number" ? volume : 0.06;
    const attack = Math.max(0.001, opts.attack || 0.012);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(peak, start + attack);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    oscillator.connect(gain);
    gain.connect(gameOutput(ctx, opts.pan));
    oscillator.start(start);
    oscillator.stop(start + duration + 0.03);
  }

  function gameNoise(ctx, start, duration, filterType, frequency, volume, options) {
    const opts = options || {};
    const source = ctx.createBufferSource();
    source.buffer = gameNoiseBuffer(ctx);
    const filter = ctx.createBiquadFilter();
    filter.type = filterType || "bandpass";
    filter.frequency.setValueAtTime(frequency || 3000, start);
    if (opts.sweep) {
      filter.frequency.exponentialRampToValueAtTime(Math.max(60, opts.sweep), start + duration);
    }
    filter.Q.value = typeof opts.q === "number" ? opts.q : 1.1;
    const gain = ctx.createGain();
    const peak = typeof volume === "number" ? volume : 0.08;
    const attack = Math.max(0.001, opts.attack || 0.008);
    gain.gain.setValueAtTime(0.0001, start);
    gain.gain.exponentialRampToValueAtTime(peak, start + attack);
    gain.gain.exponentialRampToValueAtTime(0.0001, start + duration);
    source.connect(filter);
    filter.connect(gain);
    gain.connect(gameOutput(ctx, opts.pan));
    source.start(start);
    source.stop(start + duration + 0.03);
  }

  // Шелест карты по сукну: три коротких шумовых слоя на разных частотах плюс
  // глухой «шлёпок» от касания стола.
  function gameCardSwish(ctx, start) {
    const base = gameRand(2400, 3400);
    for (let layer = 0; layer < 3; layer += 1) {
      gameNoise(
        ctx,
        start + layer * 0.03,
        gameRand(0.05, 0.075),
        "bandpass",
        base + layer * 640,
        0.26 - layer * 0.06,
        { q: 1.4, attack: 0.004, pan: gameRand(-0.25, 0.25) }
      );
    }
    gameTone(ctx, start + 0.008, gameRand(165, 215), 0.055, "triangle", 0.2, {
      attack: 0.003,
      pan: gameRand(-0.15, 0.15),
    });
  }

  // Добор нескольких карт: частые короткие шелесты с разным тембром.
  function gameCardDeal(ctx, start) {
    const layers = 3 + Math.floor(Math.random() * 2);
    for (let index = 0; index < layers; index += 1) {
      gameNoise(
        ctx,
        start + index * 0.052,
        gameRand(0.04, 0.06),
        "bandpass",
        gameRand(2300, 3700),
        0.2,
        { q: 1.25, attack: 0.003, pan: gameRand(-0.35, 0.35) }
      );
    }
  }

  // Деревянная фигура на доске: низкий стук корпуса, призвук и шорох о клетку.
  function gameWoodPiece(ctx, start) {
    const pitch = gameRand(132, 168);
    gameTone(ctx, start, pitch, 0.075, "triangle", 0.34, {
      attack: 0.002,
      glide: pitch * 0.72,
      pan: gameRand(-0.2, 0.2),
    });
    gameTone(ctx, start + 0.008, pitch * 2.05, 0.05, "sine", 0.16, { attack: 0.002 });
    gameNoise(ctx, start, 0.03, "bandpass", gameRand(700, 1050), 0.2, { q: 2.4, attack: 0.001 });
  }

  // Пластиковая шашка: звонкий щелчок с коротким высоким призвуком.
  function gamePlasticPiece(ctx, start) {
    const pitch = gameRand(290, 360);
    gameTone(ctx, start, pitch, 0.045, "square", 0.15, {
      attack: 0.001,
      glide: pitch * 0.7,
      pan: gameRand(-0.2, 0.2),
    });
    gameTone(ctx, start, pitch * 1.7, 0.032, "triangle", 0.14, { attack: 0.001 });
    gameNoise(ctx, start, 0.03, "bandpass", gameRand(2100, 2800), 0.22, { q: 2, attack: 0.001 });
  }

  // Нарды: стук фишки о деревянную доску и мягкий отскок.
  function gameBackgammon(ctx, start) {
    gameWoodPiece(ctx, start);
    gameNoise(ctx, start + 0.06, 0.05, "bandpass", gameRand(1000, 1300), 0.12, {
      q: 2.5,
      attack: 0.002,
    });
  }

  // Бросок костей: сухая дробь из коротких щелчков.
  function gameDiceRoll(ctx, start) {
    for (let index = 0; index < 5; index += 1) {
      gameNoise(
        ctx,
        start + index * 0.045 + Math.random() * 0.015,
        0.03,
        "highpass",
        gameRand(1500, 2500),
        0.2,
        { q: 0.9, attack: 0.001, pan: gameRand(-0.4, 0.4) }
      );
    }
    gameTone(ctx, start + 0.02, gameRand(180, 220), 0.05, "triangle", 0.16, { attack: 0.002 });
  }

  // Крестики-нолики: маркер/мел рисует по доске — мягкие шумовые штрихи с
  // плавной атакой и высоким «скрипом» поверхности.
  function gameMarkStroke(ctx, start) {
    for (let stroke = 0; stroke < 2; stroke += 1) {
      const begin = start + stroke * 0.075;
      gameNoise(ctx, begin, 0.09, "bandpass", gameRand(1500, 2200), 0.24, {
        q: 1.1,
        attack: 0.02,
        sweep: gameRand(2400, 2900),
        pan: gameRand(-0.3, 0.3),
      });
    }
    gameTone(ctx, start + 0.02, gameRand(1450, 1750), 0.11, "sine", 0.09, {
      attack: 0.02,
      glide: 1050,
    });
  }

  // Покерная фишка: металлический тик о стол.
  function gameChip(ctx, start) {
    gameTone(ctx, start, gameRand(600, 700), 0.05, "triangle", 0.26, {
      attack: 0.001,
      glide: 470,
      pan: gameRand(-0.3, 0.3),
    });
    gameNoise(ctx, start, 0.02, "bandpass", 3400, 0.14, { q: 2.6, attack: 0.001 });
  }

  function gameWinJingle(ctx, start) {
    [523.25, 659.25, 783.99, 1046.5].forEach((frequency, index) => {
      gameTone(ctx, start + index * 0.1, frequency, 0.2, "triangle", 0.24, { attack: 0.006 });
    });
    gameNoise(ctx, start + 0.02, 0.25, "highpass", 2200, 0.1, { attack: 0.01 });
  }

  // Очередь дошла до игрока: две ноты вверх — «твой ход».
  function gameTurnChime(ctx, start) {
    gameTone(ctx, start, 659.25, 0.12, "sine", 0.16, { attack: 0.006 });
    gameTone(ctx, start + 0.11, 987.77, 0.16, "sine", 0.16, { attack: 0.006 });
  }

  // Тип звука выбирается по игре и по тому, что именно изменилось в состоянии:
  // ход картой отличается от добора, бросок костей — от перестановки фишки.
  function gameSoundKindFor(gameId, view, prev) {
    const now = view || {};
    const before = prev || {};
    switch (gameId) {
      case "chess":
        return "wood";
      case "checkers":
        return "plastic";
      case "backgammon":
        return String(now.dice || "") !== String(before.dice || "") ? "dice" : "backgammon";
      case "tictactoe":
        return "mark";
      case "battleship":
        return Number(now.events || 0) % 3 === 0 ? "splash" : "shot";
      case "poker":
        return Number(now.pot || 0) > Number(before.pot || 0) ? "chip" : "card";
      case "durak":
      case "kozel":
      case "cvetosbros": {
        const handNow = Number(now.hand);
        const handBefore = Number(before.hand);
        if (handNow >= 0 && handBefore >= 0 && handNow > handBefore) {
          return "deal";
        }
        return "card";
      }
      default:
        return "click";
    }
  }

  function playGameSound(kind, gameId, step, delay) {
    if (!gameSoundEnabled() || state.perf.active) {
      return;
    }
    const ctx = gameAudioContext();
    if (!ctx) {
      return;
    }
    const shift = typeof delay === "number" && delay > 0 ? delay : 0;
    const play = () => {
      const start = ctx.currentTime + 0.01 + shift;
      const type = kind || gameSoundKindFor(gameId, null, null);
      state.gameSoundPlays += 1;
      if (type === "win") {
        gameWinJingle(ctx, start);
        return;
      }
      if (type === "turn") {
        gameTurnChime(ctx, start);
        return;
      }
      if (type === "card") {
        gameCardSwish(ctx, start);
        return;
      }
      if (type === "deal" || type === "draw") {
        gameCardDeal(ctx, start);
        return;
      }
      if (type === "wood" || type === "piece") {
        gameWoodPiece(ctx, start);
        return;
      }
      if (type === "plastic") {
        gamePlasticPiece(ctx, start);
        return;
      }
      if (type === "backgammon") {
        gameBackgammon(ctx, start);
        return;
      }
      if (type === "dice") {
        gameDiceRoll(ctx, start);
        return;
      }
      if (type === "mark") {
        gameMarkStroke(ctx, start);
        return;
      }
      if (type === "chip") {
        gameChip(ctx, start);
        return;
      }
      if (type === "shot") {
        gameNoise(ctx, start, 0.2, "lowpass", 640, 0.3, { q: 0.8, attack: 0.004 });
        gameTone(ctx, start, 108, 0.16, "sawtooth", 0.16, { attack: 0.004, glide: 70 });
        return;
      }
      if (type === "splash") {
        gameNoise(ctx, start, 0.2, "bandpass", 880, 0.22, { q: 1.2, attack: 0.01 });
        gameNoise(ctx, start + 0.05, 0.14, "bandpass", 1600, 0.16, { q: 1.2, attack: 0.008 });
        return;
      }
      gameTone(ctx, start, 880, 0.06, "triangle", 0.24, { attack: 0.003 });
    };
    if (ctx.state === "suspended") {
      ctx.resume().then(play).catch(() => {
        /* звук появится после первого действия пользователя */
      });
    } else {
      play();
    }
  }

  // Снимок стола. Журнал наружу приходит окном из 6 строк, поэтому прирост
  // журнала ничего не значит: сервер присылает номер события `events`, и звук
  // играется на каждый ход. Без этого поля (старая сборка) сравниваем
  // последнюю запись журнала, очередь хода и доску.
  function maybePlayGameSounds(table, view) {
    if (!table || !table.id || !table.started) {
      state.gameSoundPrev = null;
      return;
    }
    const log = Array.isArray(view.log) ? view.log : [];
    const prev = state.gameSoundPrev;
    const eventsRaw = Number(view.events);
    const snap = {
      id: String(table.id),
      gameId: String(table.gameId || ""),
      events: Number.isFinite(eventsRaw) ? eventsRaw : -1,
      finished: Boolean(table.finished),
      hand: Array.isArray(view.hand) ? view.hand.length : -1,
      dice: Array.isArray(view.dice) ? view.dice.join(",") : "",
      pot: Number(view.pot || 0),
      cells: Array.isArray(view.cells) ? view.cells.join("") : "",
      logTail: log.length ? String(log[log.length - 1]) : "",
      turn: view.turn == null ? -1 : Number(view.turn),
      seat: table.yourSeat == null ? -1 : Number(table.yourSeat),
    };
    state.gameSoundPrev = snap;
    // Партия открыта в отдельном окне: звуки играет оно, а не главное окно.
    if (state.gamesMiniNative && !state.gameMiniWindow) {
      return;
    }
    if (!prev || prev.id !== snap.id || prev.gameId !== snap.gameId) {
      return;
    }
    if (snap.finished && !prev.finished) {
      playGameSound("win", snap.gameId, snap.events);
      return;
    }
    let added = 0;
    if (snap.events >= 0 && prev.events >= 0) {
      added = snap.events - prev.events;
    } else if (
      snap.logTail !== prev.logTail ||
      snap.turn !== prev.turn ||
      snap.cells !== prev.cells ||
      snap.dice !== prev.dice
    ) {
      added = 1;
    }
    if (added <= 0) {
      return;
    }
    const kind = gameSoundKindFor(snap.gameId, snap, prev);
    const plays = Math.min(added, 3);
    for (let index = 0; index < plays; index += 1) {
      playGameSound(kind, snap.gameId, prev.events + index + 1, index * 0.12);
    }
    const mineNow = snap.seat >= 0 && snap.turn >= 0 && snap.turn === snap.seat;
    const mineBefore = prev.seat >= 0 && prev.turn >= 0 && prev.turn === prev.seat;
    if (mineNow && !mineBefore && !snap.finished) {
      playGameSound("turn", snap.gameId, snap.events, plays * 0.12);
    }
  }

  async function loadDenoiseWasm() {
    if (state.denoiseWasm) {
      return state.denoiseWasm;
    }
    const response = await fetch("/static/vendor/rnnoise/rnnoise.wasm", {
      cache: "force-cache",
    });
    if (!response.ok) {
      throw new Error(`Не удалось загрузить rnnoise.wasm (HTTP ${response.status})`);
    }
    state.denoiseWasm = await response.arrayBuffer();
    return state.denoiseWasm;
  }

  function waitWorkletReady(node, timeout) {
    const limit = typeof timeout === "number" ? timeout : 6000;
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer = 0;
      const finish = (error) => {
        if (settled) {
          return;
        }
        settled = true;
        window.clearTimeout(timer);
        if (error) {
          reject(error);
        } else {
          resolve();
        }
      };
      timer = window.setTimeout(() => {
        finish(new Error("RNNoise не загрузился вовремя"));
      }, limit);
      node.port.onmessage = (event) => {
        const data = event.data || {};
        if (data.type === "ready") {
          finish(null);
        } else if (data.type === "error") {
          const details = data.env ? " " + JSON.stringify(data.env) : "";
          finish(new Error((data.message || "RNNoise недоступен") + details));
        }
      };
    });
  }

  async function startDenoise(rawStream, keepRawOnFailure = false) {
    let source = null;
    let node = null;
    let gain = null;
    let dest = null;
    try {
      const ctx = await ensureAudioContext();
      if (!ctx) {
        throw new Error("AudioContext недоступен");
      }
      if (ctx.sampleRate !== 48000) {
        throw new Error("RNNoise требует частоту 48000 Гц");
      }
      if (ctx.state === "suspended") {
        try {
          await ctx.resume();
        } catch (error) {
          /* контекст останется прежним */
        }
      }
      if (!state.workletReady) {
        await ctx.audioWorklet.addModule("/static/rnnoise-worklet.js");
        state.workletReady = true;
      }
      source = ctx.createMediaStreamSource(rawStream);
      const wasmBytes = await loadDenoiseWasm();
      node = new AudioWorkletNode(ctx, "garnyds-denoise", {
        numberOfInputs: 1,
        numberOfOutputs: 1,
        outputChannelCount: [1],
        processorOptions: { wasm: wasmBytes },
      });
      dest = ctx.createMediaStreamDestination();
      // Гейт микрофона: у трека MediaStreamAudioDestinationNode enabled
      // не даёт тишины, поэтому мьют делаем через GainNode.
      gain = ctx.createGain();
      gain.gain.value = state.micOn === false ? 0 : 1;
      source.connect(node);
      node.connect(gain);
      gain.connect(dest);
      await waitWorkletReady(node, 6000);
      const track = dest.stream.getAudioTracks()[0];
      if (!track) {
        throw new Error("Нет выходной аудиодорожки");
      }
      state.denoise = { ctx, source, node, gain, dest, raw: rawStream };
      state.denoiseError = "";
      return track;
    } catch (error) {
      state.denoiseError = String((error && error.message) || error || "RNNoise");
      try {
        if (source) {
          source.disconnect();
        }
      } catch (disconnectError) {
        /* уже отключён */
      }
      try {
        if (node) {
          node.disconnect();
        }
      } catch (disconnectError) {
        /* уже отключён */
      }
      try {
        if (gain) {
          gain.disconnect();
        }
      } catch (disconnectError) {
        /* уже отключён */
      }
      try {
        if (node && node.port) {
          node.port.postMessage({ type: "close" });
        }
      } catch (closeError) {
        /* порт уже закрыт */
      }
      try {
        if (dest) {
          dest.stream.getTracks().forEach((trackItem) => trackItem.stop());
        }
      } catch (stopError) {
        /* уже остановлены */
      }
      try {
        if (!keepRawOnFailure) {
          rawStream.getTracks().forEach((trackItem) => trackItem.stop());
        }
      } catch (stopError) {
        /* уже остановлены */
      }
      throw error;
    }
  }

  function teardownDenoise(current) {
    if (!current) {
      return;
    }
    try {
      if (current.node && current.node.port) {
        current.node.port.postMessage({ type: "close" });
      }
    } catch (error) {
      /* порт уже закрыт */
    }
    try {
      current.source.disconnect();
    } catch (error) {
      /* уже отключён */
    }
    try {
      current.node.disconnect();
    } catch (error) {
      /* уже отключён */
    }
    try {
      if (current.gain) {
        current.gain.disconnect();
      }
    } catch (error) {
      /* уже отключён */
    }
    try {
      current.dest.stream.getTracks().forEach((trackItem) => trackItem.stop());
    } catch (error) {
      /* уже остановлены */
    }
    try {
      if (current.raw) {
        current.raw.getTracks().forEach((trackItem) => trackItem.stop());
      }
    } catch (error) {
      /* уже остановлены */
    }
    if (state.denoise === current) {
      state.denoise = null;
    }
  }
  async function buildAudioTrack(mode) {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error("getUserMedia недоступен");
    }
    if (mode === "smart") {
      const raw = await getMicStream(false);
      return startDenoise(raw);
    }
    const stream = await getMicStream(mode === "basic");
    const track = stream.getAudioTracks()[0];
    if (!track) {
      throw new Error("Нет аудиодорожки");
    }
    return track;
  }

  function replaceLocalAudioTrack(newTrack, keepPrevious = false) {
    const previous = state.localStream
      ? state.localStream.getAudioTracks()[0]
      : null;
    if (state.localStream) {
      if (previous && previous !== newTrack) {
        state.localStream.removeTrack(previous);
      }
      if (!state.localStream.getAudioTracks().includes(newTrack)) {
        state.localStream.addTrack(newTrack);
      }
    } else {
      state.localStream = new MediaStream([newTrack]);
    }
    const on = state.micOn !== false;
    try {
      newTrack.enabled = on;
    } catch (error) {
      /* трек уже закрыт */
    }
    for (const peer of peerList()) {
      const sender = ensureMicSender(peer);
      if (!sender) {
        if (state.localStream) {
          try {
            peer.micSender = peer.pc.addTrack(newTrack, state.localStream);
          } catch (error) {
            /* игнорируем */
          }
        }
        continue;
      }
      sender.replaceTrack(on ? newTrack : null).catch(() => {
        showToast("Не удалось применить шумодав к соединению");
      });
    }
    if (state.denoise && state.denoise.gain) {
      try {
        state.denoise.gain.gain.value = on ? 1 : 0;
      } catch (error) {
        /* узел уже отключён */
      }
    }
    if (ui.localVideo) {
      ui.localVideo.srcObject = state.localStream;
    }
    restartAnalyser("local", state.localStream);
    if (previous && previous !== newTrack && !keepPrevious) {
      try {
        previous.stop();
      } catch (error) {
        /* уже остановлена */
      }
    }
  }

  function updateNoiseButton() {
    if (ui.noiseBtn) {
      ui.noiseBtn.classList.toggle("is-off", state.noiseMode === "off");
      ui.noiseBtn.classList.toggle("is-smart", state.noiseMode === "smart");
      ui.noiseBtn.title = NOISE_TITLES[state.noiseMode] || NOISE_TITLES.basic;
    }
    if (ui.noiseCaption) {
      ui.noiseCaption.textContent =
        NOISE_CAPTIONS[state.noiseMode] || NOISE_CAPTIONS.basic;
    }
  }
  async function setNoiseMode(nextMode, options) {
    const opts = options || {};
    const mode = NOISE_MODES.indexOf(nextMode) >= 0 ? nextMode : "basic";
    if (!state.localStream) {
      state.noiseMode = mode;
      updateNoiseButton();
      persistNoiseMode();
      return mode;
    }

    const previousTrack = state.localStream.getAudioTracks()[0] || null;
    const previousDenoise = state.denoise;

    let newTrack = null;
    let applied = mode;
    try {
      newTrack = await buildAudioTrack(mode);
    } catch (error) {
      if (mode === "smart") {
        try {
          newTrack = await buildAudioTrack("basic");
          applied = "basic";
        } catch (fallbackError) {
          showToast("Не удалось переключить шумоподавление");
          return state.noiseMode;
        }
      } else {
        showToast("Не удалось переключить шумоподавление");
        return state.noiseMode;
      }
    }

    newTrack.enabled = state.micOn;
    replaceLocalAudioTrack(newTrack);
    teardownDenoise(previousDenoise);
    if (previousTrack && previousTrack !== newTrack) {
      try {
        previousTrack.stop();
      } catch (error) {
        /* уже остановлена */
      }
    }

    state.noiseMode = applied;
    updateNoiseButton();
    if (opts.persist !== false) {
      persistNoiseMode();
    }
    // Умный шумодав выключен — буфер WASM (несколько сотен килобайт) больше не
    // нужен: заново он загрузится только при следующем включении RNNoise.
    if (applied !== "smart" && !state.denoise) {
      state.denoiseWasm = null;
    }
    if (applied !== mode && !opts.silent) {
      showToast("Умный шумодав недоступен — включено базовое шумоподавление");
    } else if (!opts.silent) {
      showToast("Шумодав: " + (NOISE_CAPTIONS[applied] || ""));
    }
    return applied;
  }

  function cycleNoiseMode() {
    const index = NOISE_MODES.indexOf(state.noiseMode);
    const next = NOISE_MODES[(index + 1) % NOISE_MODES.length];
    setNoiseMode(next);
  }

  function persistNoiseMode() {
    try {
      window.localStorage.setItem("garnyds.noise", state.noiseMode);
    } catch (error) {
      /* localStorage может быть недоступен */
    }
  }

  function restoreNoiseMode() {
    try {
      const stored = window.localStorage.getItem("garnyds.noise");
      if (stored === "off") {
        // Старые настройки: «выключено» больше не поддерживается.
        state.noiseMode = "basic";
        window.localStorage.setItem("garnyds.noise", state.noiseMode);
      } else if (stored && NOISE_MODES.indexOf(stored) >= 0) {
        state.noiseMode = stored;
      } else {
        state.noiseMode = "smart";
      }
    } catch (error) {
      /* localStorage может быть недоступен */
    }
    updateNoiseButton();
  }
  // ------------------------- Индикация речи и звук ------------------------- //
  const SPEAK_THRESHOLD = 0.09;
  const SPEAK_HOLD_MS = 260;

  // Приглушение фильма, когда в кинозале говорит собеседник. Громкость
  // меняется у того, кто слушает, а не у говорящего: анализатор своего
  // микрофона («local») в этом детекторе не участвует вовсе.
  const CINEMA_DUCK_FACTOR = 0.35; // множитель громкости фильма под голос (~ -9 дБ)
  const CINEMA_DUCK_STEP = 0.2; // шаг плавной рампы за один тик метража (80 мс)
  const CINEMA_DUCK_GATE = 0.05; // абсолютный порог уровня речи
  const CINEMA_DUCK_FLOOR = 2.2; // речь громче шумового фона во столько раз
  const CINEMA_DUCK_SHARE = 0.45; // доля энергии в речевой полосе
  const CINEMA_DUCK_ATTACK_MS = 160; // речь должна звучать не меньше двух тиков
  const CINEMA_DUCK_HOLD_MS = 900; // пауза между словами не снимает приглушение
  const CINEMA_SPEECH_LOW = 300; // нижняя граница речевой полосы, Гц
  const CINEMA_SPEECH_HIGH = 3400; // верхняя граница речевой полосы, Гц

  function stopAnalyser(key) {
    const entry = state.analysers.get(key);
    if (!entry) {
      return;
    }
    state.analysers.delete(key);
    // Голос ушёл вместе с анализатором: приглушение больше не должно висеть.
    state.cinemaDuck.voices.delete(key);
    try {
      entry.source.disconnect();
    } catch (error) {
      /* уже отключён */
    }
    try {
      entry.analyser.disconnect();
    } catch (error) {
      /* уже отключён */
    }
  }

  function restartAnalyser(key, stream) {
    const ctx = createAudioContext();
    if (!ctx || !stream || !stream.getAudioTracks().length) {
      return;
    }
    stopAnalyser(key);
    let source = null;
    let analyser = null;
    try {
      source = ctx.createMediaStreamSource(stream);
      analyser = ctx.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0.55;
      source.connect(analyser);
    } catch (error) {
      return;
    }
    state.analysers.set(key, {
      source,
      analyser,
      data: new Uint8Array(analyser.frequencyBinCount),
      // Спектр для речевого детектора приглушения фильма.
      freq: new Uint8Array(analyser.frequencyBinCount),
      sampleRate: Number(ctx.sampleRate) || 48000,
      fftSize: Number(analyser.fftSize) || 512,
    });
    if (ctx.state === "suspended") {
      ctx.resume().catch(() => {});
    }
    startMeterLoop();
  }

  function startMeterLoop() {
    if (state.meterTimer) {
      return;
    }
    // Метраж — только индикатор активности: 60 кадров в секунду ему не нужны, а
    // каждый кадр читает все анализаторы. Считаем ~12 раз в секунду и молчим,
    // когда окно скрыто или включён режим экономии. Таймер, а не
    // requestAnimationFrame: на телефоне кадровый цикл будил композитор
    // WebView каждый кадр весь звонок.
    const METER_FRAME_MS = 80;
    const tick = () => {
      if (state.analysers.size === 0) {
        stopMeterLoop();
        return;
      }
      if (document.hidden || state.perf.active) {
        // Голос сейчас не посчитать: приглушение снимаем, иначе фильм
        // остался бы тихим до возврата окна.
        cinemaDuckReset();
        return;
      }
      state.analysers.forEach((entry, key) => {
        let level = 0;
        try {
          entry.analyser.getByteTimeDomainData(entry.data);
          let sum = 0;
          for (let i = 0; i < entry.data.length; i += 1) {
            const value = (entry.data[i] - 128) / 128;
            sum += value * value;
          }
          level = Math.min(1, Math.sqrt(sum / entry.data.length) * 4);
        } catch (error) {
          level = 0;
        }
        applyMeterLevel(key, level, entry);
      });
      cinemaDuckStep();
    };
    state.meterTimer = window.setInterval(tick, METER_FRAME_MS);
  }

  // Останавливает опрос анализаторов микрофона/собеседников.
  function stopMeterLoop() {
    if (state.meterTimer) {
      window.clearInterval(state.meterTimer);
      state.meterTimer = 0;
    }
    // Опрос остановлен — голос не отслеживается, громкость фильма обычная.
    cinemaDuckReset();
  }

  function applyMeterLevel(key, level, entry) {
    const now = Date.now();
    const loud = level > SPEAK_THRESHOLD;
    // Речевой детектор считаем до проверок карточки: голос собеседника
    // слышен независимо от того, нарисована ли его плитка.
    cinemaDuckObserve(key, level, entry ? cinemaSpeechShare(entry) : 0, now);
    if (key === "local") {
      const allowed = state.micOn && state.inCall;
      if (loud && allowed) {
        state.speakingUntil.set("local", now + SPEAK_HOLD_MS);
      }
      const active = allowed && (now < (state.speakingUntil.get("local") || 0));
      if (ui.localCard) {
        ui.localCard.classList.toggle("is-speaking", active);
      }
      if (ui.localSpeak) {
        ui.localSpeak.classList.toggle("is-on", active);
      }
      return;
    }
    const peer = state.peers.get(key);
    if (!peer || !peer.card) {
      return;
    }
    const allowed = peer.micOn !== false;
    if (loud && allowed) {
      state.speakingUntil.set(key, now + SPEAK_HOLD_MS);
    }
    const active = allowed && now < (state.speakingUntil.get(key) || 0);
    peer.card.classList.toggle("is-speaking", active);
    if (peer.speakDot) {
      peer.speakDot.classList.toggle("is-on", active);
    }
  }

  // ------------------- Приглушение фильма под голос ------------------------ //

  // Доля энергии в речевой полосе (300–3400 Гц) от общей энергии спектра.
  // У голоса основная энергия в середине, у шороха и шипения — выше,
  // поэтому доля для речи высокая, а для шороха низкая.
  function cinemaSpeechShare(entry) {
    const analyser = entry ? entry.analyser : null;
    const freq = entry ? entry.freq : null;
    if (!analyser || !freq || !freq.length) {
      return 0;
    }
    if (typeof analyser.getByteFrequencyData !== "function") {
      return 0;
    }
    try {
      analyser.getByteFrequencyData(freq);
    } catch (error) {
      return 0;
    }
    const rate = Number(entry.sampleRate) || 48000;
    const size = Number(entry.fftSize) || Number(analyser.fftSize) || 512;
    const binHz = rate / size;
    let band = 0;
    let total = 0;
    for (let i = 0; i < freq.length; i += 1) {
      const value = freq[i] / 255;
      const energy = value * value;
      total += energy;
      const hz = i * binHz;
      if (hz >= CINEMA_SPEECH_LOW && hz <= CINEMA_SPEECH_HIGH) {
        band += energy;
      }
    }
    return total > 0 ? band / total : 0;
  }

  function cinemaDuckVoice(key) {
    const voices = state.cinemaDuck.voices;
    let voice = voices.get(key);
    if (!voice) {
      voice = { until: 0, runSince: 0, floor: 0.02 };
      voices.set(key, voice);
    }
    return voice;
  }

  // Речевой детектор: короткий щелчок и ровный шорох приглушения не дают.
  // Голос засчитывается, когда он громче шумового фона, лёг в речевую полосу
  // спектра и держится заметное время подряд.
  function cinemaDuckObserve(key, level, share, now) {
    // Свой микрофон не считается: приглушается фильм у слушателя, а голос
    // говорящего приходит к нему отдельной дорожкой собеседника.
    if (key === "local") {
      state.cinemaDuck.voices.delete(key);
      return;
    }
    const peer = state.peers.get(key);
    if (!peer || peer.micOn === false) {
      state.cinemaDuck.voices.delete(key);
      return;
    }
    const voice = cinemaDuckVoice(key);
    const spoken =
      level >= CINEMA_DUCK_GATE &&
      level >= voice.floor * CINEMA_DUCK_FLOOR &&
      share >= CINEMA_DUCK_SHARE;
    if (spoken) {
      if (!voice.runSince) {
        voice.runSince = now;
      }
      // Под речью шумовой пол почти не растёт, иначе долгая фраза «обучила»
      // бы фон и перестала считаться голосом.
      voice.floor += (level - voice.floor) * 0.002;
      if (now - voice.runSince >= CINEMA_DUCK_ATTACK_MS) {
        voice.until = now + CINEMA_DUCK_HOLD_MS;
      }
      return;
    }
    voice.runSince = 0;
    // В тишине планка опускается быстро, на шуме почти стоит: так громкий
    // шорох не поднимает порог настолько, чтобы потом не сработал голос.
    const alpha = level < voice.floor ? 0.25 : 0.004;
    voice.floor += (level - voice.floor) * alpha;
  }

  function cinemaDuckWanted() {
    if (!state.cinemaSource || !state.cinemaSource.url) {
      return false;
    }
    const now = Date.now();
    let active = false;
    state.cinemaDuck.voices.forEach((voice) => {
      if (now < voice.until) {
        active = true;
      }
    });
    return active;
  }

  // Плавно ведём громкость фильма к цели: приглушение не «щёлкает».
  function cinemaDuckStep() {
    const duck = state.cinemaDuck;
    const target = cinemaDuckWanted() ? CINEMA_DUCK_FACTOR : 1;
    const diff = target - duck.level;
    if (Math.abs(diff) < 0.01) {
      if (duck.level !== target) {
        duck.level = target;
        cinemaApplyVolume();
      }
      return;
    }
    duck.level +=
      diff > 0 ? Math.min(CINEMA_DUCK_STEP, diff) : Math.max(-CINEMA_DUCK_STEP, diff);
    cinemaApplyVolume();
  }

  // Сброс приглушения: фильм снова звучит с обычной громкостью зрителя.
  function cinemaDuckReset() {
    const duck = state.cinemaDuck;
    duck.voices.clear();
    if (duck.level === 1) {
      return;
    }
    duck.level = 1;
    cinemaApplyVolume();
  }

  function isPeerMuted(peerId) {
    return state.mutedPeers.has(String(peerId || ""));
  }

  function peerAudioElements(peer) {
    if (!peer.audioEls) {
      peer.audioEls = new Map();
    }
    return peer.audioEls;
  }

  function applyPeerMute(peer) {
    const muted = isPeerMuted(peer.id);
    peerAudioElements(peer).forEach((entry) => {
      try {
        entry.el.muted = muted;
        entry.el.volume = 1;
      } catch (error) {
        /* элемент уже удалён */
      }
    });
    // Страховка: если трек был пересоздан и элемент потерял запись в Map,
    // всё равно глушим все <audio> этого участника по data-peer.
    document
      .querySelectorAll('audio[data-role="peer-audio-track"]')
      .forEach((el) => {
        if (el.dataset.peer !== peer.id) {
          return;
        }
        try {
          el.muted = muted;
          el.volume = 1;
        } catch (error) {
          /* элемент уже удалён */
        }
      });
    if (peer.audioBtn) {
      peer.audioBtn.classList.toggle("is-muted", muted);
      peer.audioBtn.title = muted
        ? "Включить звук участника"
        : "Отключить звук участника (только у вас)";
      const use = peer.audioBtn.querySelector("use");
      if (use) {
        use.setAttribute("href", muted ? "#i-volume-off" : "#i-volume");
      }
    }
  }

  function togglePeerMute(peerId) {
    const id = String(peerId || "");
    const peer = state.peers.get(id);
    if (!peer) {
      return false;
    }
    if (state.mutedPeers.has(id)) {
      state.mutedPeers.delete(id);
    } else {
      state.mutedPeers.add(id);
    }
    applyPeerMute(peer);
    showToast(
      state.mutedPeers.has(id)
        ? `${cleanName(peer.name)}: звук отключён только у вас`
        : `${cleanName(peer.name)}: звук снова включён`
    );
    return state.mutedPeers.has(id);
  }

  function removeRemoteAudioElement(peer, trackId) {
    const elements = peerAudioElements(peer);
    const entry = elements.get(trackId);
    if (!entry) {
      return;
    }
    elements.delete(trackId);
    const audio = entry.el;
    try {
      audio.pause();
    } catch (error) {
      /* уже остановлено */
    }
    audio.srcObject = null;
    if (audio.parentNode) {
      audio.parentNode.removeChild(audio);
    }
    const index = state.blockedAudio.indexOf(audio);
    if (index >= 0) {
      state.blockedAudio.splice(index, 1);
    }
  }

  // На каждый входящий аудиотрек — свой <audio>: голос и системный звук
  // демонстрации экрана приходят разными треками, поэтому так гарантированно
  // слышны оба, а мьют участника глушит их все сразу.
  function attachRemoteTrackAudio(peer, track) {
    if (!peer || !track || track.kind !== "audio") {
      return null;
    }
    const elements = peerAudioElements(peer);
    const existing = elements.get(track.id);
    if (existing && existing.track === track) {
      applyPeerMute(peer);
      return existing.el;
    }
    if (existing) {
      removeRemoteAudioElement(peer, track.id);
    }
    const audio = new Audio();
    audio.autoplay = true;
    audio.playsInline = true;
    audio.volume = 1;
    audio.srcObject = new MediaStream([track]);
    audio.style.display = "none";
    audio.dataset.role = "peer-audio-track";
    audio.dataset.trackId = track.id;
    audio.dataset.peer = peer.id;
    audio.muted = isPeerMuted(peer.id);
    document.body.appendChild(audio);
    elements.set(track.id, { el: audio, track });
    audio.play().catch(() => {
      if (state.blockedAudio.indexOf(audio) < 0) {
        state.blockedAudio.push(audio);
      }
    });
    track.addEventListener("ended", () => {
      removeRemoteAudioElement(peer, track.id);
    });
    applyPeerMute(peer);
    return audio;
  }

  function attachRemoteAudio(peer, stream) {
    if (!peer || !stream) {
      return;
    }
    const tracks = stream.getAudioTracks();
    tracks.forEach((track) => attachRemoteTrackAudio(peer, track));
    const elements = peerAudioElements(peer);
    const stale = [];
    elements.forEach((entry, id) => {
      if (tracks.indexOf(entry.track) < 0) {
        stale.push(id);
      }
    });
    stale.forEach((id) => removeRemoteAudioElement(peer, id));
    applyPeerMute(peer);
  }

  function detachRemoteAudio(peer) {
    const elements = peerAudioElements(peer);
    const ids = [];
    elements.forEach((entry, id) => ids.push(id));
    ids.forEach((id) => removeRemoteAudioElement(peer, id));
  }

  function resumeBlockedAudio() {
    if (state.blockedAudio.length === 0) {
      return;
    }
    const pending = state.blockedAudio.slice();
    state.blockedAudio.length = 0;
    pending.forEach((audio) => {
      audio.play().catch(() => {
        state.blockedAudio.push(audio);
      });
    });
  }
  // ------------------------------ Карточки --------------------------------- //
  // Кружок с инициалом по центру карточки убран: при выключенной камере виден
  // ровный фон, имя и значок микрофона. Аватарка участника показывается
  // компактно рядом с именем (peer-avatar-sm), чтобы персонализация осталась.
  const PEER_CARD_HTML = `
    <video class="peer-video" autoplay playsinline muted></video>
    <div class="peer-top">
      <div class="peer-id">
        <span class="peer-avatar-sm" data-role="peer-avatar" aria-hidden="true" hidden></span>
        <span class="peer-name">Участник</span>
        <span class="participant-ping" data-role="peer-ping" hidden>—мс</span>
      </div>
      <span class="host-badge" data-role="host-badge" title="Создатель комнаты" hidden>Хост</span>
    </div>
    <div class="peer-bottom">
      <span class="speak-dot"></span>
      <span class="peer-hint">Подключение…</span>
      <button class="peer-lan" type="button" data-role="peer-lan"
        title="Скопировать виртуальный IP" hidden>—</button>
    </div>
    <div class="peer-muted"><svg class="icon"><use href="#i-mic-off"></use></svg></div>
    <button class="peer-audio-toggle" type="button" data-role="peer-audio"
      title="Отключить звук участника (только у вас)">
      <svg class="icon"><use href="#i-volume"></use></svg>
    </button>
    <button class="peer-expand" type="button" data-role="expand-remote"
      title="Развернуть на весь экран">
      <svg class="icon"><use href="#i-expand"></use></svg>
    </button>
    <div class="peer-mod" data-role="peer-mod" hidden>
      <button class="peer-mod-btn" type="button" data-role="peer-kick"
        title="Кикнуть участника из комнаты">Кик</button>
      <button class="peer-mod-btn is-ban" type="button" data-role="peer-ban"
        title="Забанить IP участника на 24 часа">Бан</button>
    </div>
  `;

  function createPeerCard(peer) {
    const card = document.createElement("article");
    card.className = "peer-card is-remote";
    card.dataset.peerId = peer.id;
    card.innerHTML = PEER_CARD_HTML;

    peer.card = card;
    peer.video = card.querySelector(".peer-video");
    if (peer.video) {
      // Звук участника идёт только через <audio>-элементы: видеоэлемент
      // с тем же потоком звучал бы вторым источником и мьют не срабатывал.
      peer.video.muted = true;
    }
    peer.avatarEl = card.querySelector('[data-role="peer-avatar"]');
    peer.nameEl = card.querySelector(".peer-name");
    peer.pingEl = card.querySelector('[data-role="peer-ping"]');
    peer.hostBadge = card.querySelector('[data-role="host-badge"]');
    peer.hintEl = card.querySelector(".peer-hint");
    peer.speakDot = card.querySelector(".speak-dot");
    peer.mutedBadge = card.querySelector(".peer-muted");
    peer.audioBtn = card.querySelector('[data-role="peer-audio"]');
    peer.expandBtn = card.querySelector(".peer-expand");
    peer.modBox = card.querySelector('[data-role="peer-mod"]');
    peer.kickBtn = card.querySelector('[data-role="peer-kick"]');
    peer.banBtn = card.querySelector('[data-role="peer-ban"]');
    peer.lanBtn = card.querySelector('[data-role="peer-lan"]');

    if (peer.lanBtn) {
      peer.lanBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        const ip = state.lanIps[peer.id] || "";
        if (!ip) {
          return;
        }
        copyText(ip)
          .then((ok) => showToast(ok ? `IP ${ip} скопирован` : "Не удалось скопировать IP"))
          .catch(() => showToast("Не удалось скопировать IP"));
      });
    }

    if (peer.kickBtn) {
      peer.kickBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        moderatePeer(peer.id, "kick");
      });
    }
    if (peer.banBtn) {
      peer.banBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        moderatePeer(peer.id, "ban");
      });
    }

    if (peer.audioBtn) {
      peer.audioBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        togglePeerMute(peer.id);
      });
    }
    if (peer.expandBtn) {
      peer.expandBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleStage(peer);
      });
    }
    const videoEl = peer.video;
    if (videoEl) {
      videoEl.addEventListener("dblclick", () => toggleStage(peer));
    }

    ui.grid.appendChild(card);
    updatePeerCard(peer);
    updateGridCount();
    return card;
  }

  function updatePeerCard(peer) {
    if (!peer.card) {
      return;
    }
    const name = cleanName(peer.name);
    if (peer.nameEl) {
      peer.nameEl.textContent = name;
      peer.nameEl.title = name;
    }
    if (peer.avatarEl) {
      paintAvatarBadge(peer.avatarEl, peer.avatar, name);
    }
    peer.card.classList.toggle("cam-off", peer.camOn === false);
    peer.card.classList.toggle("is-screen", Boolean(peer.screenOn));
    const hostPeer = Boolean(state.hostId) && state.hostId === peer.id;
    peer.card.classList.toggle("is-host", hostPeer);
    if (peer.hostBadge) {
      // Бейдж «Хост» показывает создателя комнаты всем участникам.
      peer.hostBadge.hidden = !hostPeer;
    }
    if (peer.modBox) {
      // Кик и бан доступны только хосту комнаты (сервер проверяет это же).
      const canModerate = Boolean(state.isHost && state.inCall);
      peer.modBox.hidden = !canModerate;
      // Класс отодвигает ник и плашку «Хост» влево, чтобы кнопки в правом
      // верхнем углу не наезжали на имя участника.
      peer.card.classList.toggle("has-mod", canModerate);
    }
    if (peer.mutedBadge) {
      peer.mutedBadge.classList.toggle("is-visible", peer.micOn === false);
    }
    if (peer.audioBtn) {
      applyPeerMute(peer);
    }
    updatePeerLan(peer);
    if (peer.hintEl) {
      if (peer.status !== "connected") {
        peer.hintEl.textContent = "Подключение…";
      } else if (peer.screenOn) {
        peer.hintEl.textContent = "Демонстрация экрана";
      } else if (peer.camOn === false) {
        peer.hintEl.textContent = "Камера выключена";
      } else {
        peer.hintEl.textContent = "В комнате";
      }
    }
    if (peer.video && peer.remoteStream && peer.video.srcObject !== peer.remoteStream) {
      peer.video.muted = true;
      peer.video.srcObject = peer.remoteStream;
    }
    if (peer.status !== "connected") {
      peer.card.classList.remove("is-speaking");
      if (peer.speakDot) {
        peer.speakDot.classList.remove("is-on");
      }
    }
  }

  // ------------------------------ Пинг участников --------------------------- //
  // Пинг показываем только на компьютере: на смартфоне карточки маленькие и
  // лишние getStats() каждые 3 секунды расходуют батарею.
  const PING_INTERVAL_MS = 3000;

  function pingText(ms) {
    if (ms === null || ms === undefined || !isFinite(ms)) {
      return "—мс";
    }
    return `${Math.round(ms)}мс`;
  }

  function pingColor(ms) {
    if (ms === null || ms === undefined || !isFinite(ms)) {
      return "#facc15";
    }
    if (ms < 60) {
      return "#4ade80";
    }
    if (ms <= 150) {
      return "#facc15";
    }
    return "#f87171";
  }

  function applyPeerPing(peer, ms) {
    if (!peer || !peer.pingEl) {
      return;
    }
    if (state.peerPings instanceof Map) {
      state.peerPings.set(peer.id, ms);
    }
    peer.pingEl.hidden = false;
    peer.pingEl.textContent = pingText(ms);
    peer.pingEl.title =
      ms === null || ms === undefined || !isFinite(ms)
        ? "Пинг до участника недоступен"
        : `Пинг до участника: ${Math.round(ms)} мс`;
    peer.pingEl.style.color = pingColor(ms);
  }

  function clearPeerPings() {
    state.peers.forEach((peer) => {
      if (!peer.pingEl) {
        return;
      }
      peer.pingEl.hidden = true;
      peer.pingEl.textContent = "—мс";
    });
  }

  // Пинг берётся из уже существующего соединения: пара кандидатов, которая
  // реально передаёт медиа, и её currentRoundTripTime.
  async function readPeerRtt(peer) {
    if (!peer || !peer.pc || typeof peer.pc.getStats !== "function") {
      return null;
    }
    let report = null;
    try {
      report = await peer.pc.getStats();
    } catch (error) {
      return null;
    }
    if (!report) {
      return null;
    }
    let best = null;
    report.forEach((item) => {
      if (!item || item.type !== "candidate-pair" || item.state !== "succeeded") {
        return;
      }
      const rtt = Number(item.currentRoundTripTime);
      if (!isFinite(rtt) || rtt <= 0) {
        return;
      }
      const nominated = item.nominated ? 1 : 0;
      if (!best || nominated > best.nominated) {
        best = { nominated, ms: rtt * 1000 };
      }
    });
    return best ? best.ms : null;
  }

  async function pollPeerPings() {
    if (!state.inCall || state.mobile || document.visibilityState === "hidden") {
      return;
    }
    const peers = Array.from(state.peers.values());
    for (const peer of peers) {
      if (!peer.pc) {
        continue;
      }
      const live =
        peer.pc.connectionState === "connected" || peer.status === "connected";
      if (!live) {
        continue;
      }
      const ms = await readPeerRtt(peer);
      if (ms !== null) {
        applyPeerPing(peer, ms);
      }
    }
  }

  function startPingLoop() {
    stopPingLoop();
    if (state.mobile) {
      return;
    }
    state.pingTimer = window.setInterval(() => {
      pollPeerPings();
    }, PING_INTERVAL_MS);
    pollPeerPings();
  }

  function stopPingLoop() {
    if (state.pingTimer) {
      window.clearInterval(state.pingTimer);
      state.pingTimer = null;
    }
    state.peerPings = new Map();
    clearPeerPings();
  }

  function moderatePeer(peerId, action) {
    if (!state.isHost || !state.inCall || !peerId) {
      return false;
    }
    if (action !== "kick" && action !== "ban") {
      return false;
    }
    const peer = state.peers.get(peerId);
    const name = peer ? cleanName(peer.name) : "участник";
    const sent = sendSignal({ type: "moderate", action, peerId });
    if (sent) {
      showToast(
        action === "ban"
          ? `${name}: бан по IP на 24 часа`
          : `${name} удалён(а) из комнаты`
      );
      if (action === "ban") {
        // Забаненный сразу исчезает из комнаты — обновляем список банов.
        refreshBans(true);
      }
    } else {
      showToast("Нет связи с комнатой — команда не отправлена");
    }
    return sent;
  }

  function removePeerCard(peer) {
    if (peer.card && peer.card.parentNode) {
      peer.card.parentNode.removeChild(peer.card);
    }
    peer.card = null;
    updateGridCount();
  }

  function updateGridCount() {
    const total = state.peers.size + 1;
    if (ui.grid) {
      ui.grid.dataset.count = String(Math.max(1, Math.min(MAX_PEERS, total)));
    }
    if (ui.peerCount) {
      ui.peerCount.textContent = `${total} / ${state.maxPeers || MAX_PEERS}`;
    }
  }

  function updateRoomStatus() {
    if (!state.inCall) {
      return;
    }
    const others = state.peers.size;
    if (others === 0) {
      setStatus("Ожидание участников…", "pending");
    } else if (others === 1) {
      const peer = firstPeer();
      setStatus(`В комнате: ${cleanName(peer.name)}`, "ok");
    } else {
      setStatus(`В комнате: ${others + 1} участника`, "ok");
    }
  }
  // ------------------------------ Сигналинг -------------------------------- //
  // Схема WebSocket для адреса комнаты. Приложение на смартфоне открывает
  // страницу локального сервера по http://127.0.0.1, но серверы комнаты
  // GarnyDS поднимаются с TLS (app/main.py: ssl_certfile/ssl_keyfile). Если
  // брать схему только из адресной строки, телефон уходил на ws://<IP ПК>:8000
  // и handshake к TLS-порту обрывался — «Не удалось подключиться к комнате».
  function wsSecureFor(target) {
    const page = window.location || {};
    if (page.protocol === "https:") {
      return true;
    }
    const host = hostFromUrl(String((target && target.ip) || "")).toLowerCase();
    if (!host || isLoopbackHost(host)) {
      return false;
    }
    // Тот же адрес, что и в адресной строке: страница открыта по http,
    // значит и сервер комнаты здесь без TLS (ПК без cryptography).
    const pageHost = hostFromUrl(String(page.hostname || "")).toLowerCase();
    if (pageHost && !isLoopbackHost(pageHost) && pageHost === host) {
      return false;
    }
    // Любой другой адрес — сервер комнаты GarnyDS, он всегда с TLS.
    return true;
  }

  function wsUrlFor(target, password, secure) {
    const useTls = typeof secure === "boolean" ? secure : wsSecureFor(target);
    const scheme = useTls ? "wss" : "ws";
    // IPv6-адрес в URL — только в квадратных скобках, иначе WebSocket
    // не сможет отделить адрес от порта.
    const host = hostForUrl(target.ip || "127.0.0.1");
    const port = normalizePort(target.port, DEFAULT_PORT);
    const secret = String(password || "").trim();
    // Аватарка: номер 0..7 или «auto» — тогда зверя подберёт сервер комнаты.
    const avatar = encodeURIComponent(avatarWireValue());
    const base = `${scheme}://${host}:${port}/ws?name=${encodeURIComponent(state.name)}&avatar=${avatar}`;
    // Пароль комнаты уходит в query-параметре (wss шифрует канал).
    return secret ? `${base}&pw=${encodeURIComponent(secret)}` : base;
  }
  function sendSignal(payload) {
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    try {
      state.ws.send(JSON.stringify(payload));
      return true;
    } catch (error) {
      return false;
    }
  }

  // Сколько ждём открытия сокета: живой сервер комнаты отвечает сразу, а
  // недоступный адрес молча висит — без таймаута экран звонка «залипал».
  const WS_OPEN_TIMEOUT_MS = 5000;

  function connectSignaling(target, password) {
    const secure = wsSecureFor(target);
    return attemptSignaling(target, password, secure).catch((error) => {
      // Хост без TLS (нет библиотеки cryptography) — пробуем обычный ws.
      // С https-страницы браузер блокирует ws:// (mixed content), поэтому
      // запасная попытка там только запутает и даст SecurityError.
      if (!secure || !error || !error.wsFallback || isSecurePage()) {
        throw error;
      }
      return attemptSignaling(target, password, false);
    });
  }

  // Страница открыта по https: браузер разрешает только wss.
  function isSecurePage() {
    return Boolean(window.location && window.location.protocol === "https:");
  }

  function signalingError(text, fallback) {
    // Серверные отказы приходят по-русски: переводим по словарю интерфейса.
    const error = new Error(t(text));
    error.wsFallback = Boolean(fallback);
    return error;
  }

  function attemptSignaling(target, password, secure) {
    return new Promise((resolve, reject) => {
      let settled = false;
      let timer = 0;
      const url = wsUrlFor(target, password, secure);
      // Ссылки на файлы строятся от сервера комнаты, а не от «адреса
      // приглашения»: только этот адрес гарантированно отвечает.
      state.roomBase = baseFromWsUrl(url);
      let socket = null;
      try {
        socket = new WebSocket(url);
      } catch (error) {
        // Браузер бросает SecurityError, если ws:// открывается с https-
        // страницы: вместо голого имени ошибки показываем понятный текст.
        reject(
          error && error.name === "SecurityError"
            ? signalingError(
                "Браузер блокирует незашифрованное подключение с https-страницы — откройте комнату по ссылке с https",
                false
              )
            : error
        );
        return;
      }
      state.ws = socket;
      state.welcomed = false;

      // Единая точка выхода: снимает таймаут и закрывает неудачный сокет,
      // чтобы следующая попытка (ws после wss) начиналась с чистого листа.
      const finish = (error, message) => {
        if (settled) {
          return;
        }
        settled = true;
        if (timer) {
          clearTimeout(timer);
          timer = 0;
        }
        if (!error) {
          resolve(message);
          return;
        }
        if (state.ws === socket) {
          state.ws = null;
        }
        try {
          socket.close();
        } catch (closeError) {
          // сокет уже закрыт браузером
        }
        reject(error);
      };

      timer = setTimeout(() => {
        finish(signalingError("Не удалось подключиться к комнате", true));
      }, WS_OPEN_TIMEOUT_MS);

      socket.addEventListener("open", () => {
        setStatus("Подключение к комнате…", "pending");
        // Свои LAN/туннельные адреса: по ним сервер комнаты заберёт файлы, даже
        // если внешний IP участника совпал с адресом этого же роутера (петля NAT).
        announceOwnHosts();
      });

      socket.addEventListener("message", (event) => {
        let message = null;
        try {
          message = JSON.parse(event.data);
        } catch (error) {
          return;
        }
        if (!message || typeof message !== "object") {
          return;
        }
        if (message.type === "welcome") {
          state.welcomed = true;
          finish(null, message);
        } else if (message.type === "room-full") {
          finish(signalingError("Комната заполнена", false));
          handleSignal(message);
          return;
        } else if (message.type === "bad-password") {
          finish(
            signalingError(
              message.message || "Неверный пароль комнаты",
              false
            )
          );
          return;
        } else if (message.type === "banned") {
          finish(
            signalingError(
              message.message || "Подключения с вашего IP временно заблокированы",
              false
            )
          );
          return;
        } else if (!state.welcomed) {
          state.pendingSignals.push(message);
          return;
        }
        handleSignal(message);
        if (message.type === "welcome") {
          flushPendingSignals();
        }
      });

      socket.addEventListener("error", () => {
        finish(signalingError("Не удалось подключиться к комнате", true));
      });

      socket.addEventListener("close", () => {
        if (!settled) {
          finish(signalingError("Комната закрыла соединение", true));
          return;
        }
        if (state.ws === socket) {
          handleSocketClose();
        }
      });
    });
  }
  function flushPendingSignals() {
    const pending = state.pendingSignals.slice();
    state.pendingSignals.length = 0;
    pending.forEach((message) => handleSignal(message));
  }

  // Автопереподключение: при коротком обрыве сети звонок не разваливается.
  // Пробуем вернуться в комнату на тот же адрес с тем же паролем; локальный
  // поток (микрофон/камера), ник и шифрование чата остаются на месте.
  const RECONNECT_MAX_ATTEMPTS = 5;
  const RECONNECT_DELAYS = [1000, 2000, 4000, 8000, 8000];

  function handleSocketClose() {
    if (state.leaving) {
      return;
    }
    const wasInCall = state.inCall;
    state.ws = null;
    state.welcomed = false;
    state.roomBase = "";
    if (wasInCall && state.joinIp) {
      scheduleReconnect();
      return;
    }
    if (wasInCall) {
      showToast("Соединение с комнатой потеряно");
      endCall({ silent: true });
    }
  }

  function scheduleReconnect() {
    if (state.reconnectTimer) {
      return;
    }
    state.reconnectAttempts += 1;
    if (state.reconnectAttempts > RECONNECT_MAX_ATTEMPTS) {
      state.reconnectAttempts = 0;
      showToast("Не удалось восстановить соединение с комнатой");
      endCall({ silent: true });
      return;
    }
    // Старые WebRTC-соединения уже мертвы: закрываем их, чтобы после welcome
    // сервер заново создал участников без дублей карточек.
    closeAllPeers();
    state.pendingSignals.length = 0;
    setStatus("Соединение с комнатой потеряно — переподключаюсь…", "pending");
    showToast("Соединение с комнатой потеряно — переподключаюсь…");
    const delay = RECONNECT_DELAYS[
      Math.min(state.reconnectAttempts - 1, RECONNECT_DELAYS.length - 1)
    ];
    state.reconnectTimer = window.setTimeout(() => {
      state.reconnectTimer = 0;
      const target = { ip: state.joinIp, port: state.joinPort };
      connectSignaling(target, state.joinPassword)
        .then(() => {
          state.reconnectAttempts = 0;
          if (state.inCall) {
            setStatus("Ожидание участников…", "pending");
            updateGridCount();
            updateRoomStatus();
            refreshShareInfo();
          }
        })
        .catch(() => {
          // Неудачная попытка: close-обработчик или timeout уже сбросили сокет.
          if (!state.ws) {
            scheduleReconnect();
          }
        });
    }, delay);
  }

  // ------------------- Резервная передача файла через комнату -------------- //
  // Если порты участника закрыты снаружи, сервер просит файл сообщением
  // file_need, а окно программы читает файл у себя и шлёт его бинарными
  // кадрами: 32 байта номера передачи + кусок данных (лимит WS — 64 КБ).
  // На диск сервера ничего не попадает: куски сразу уходят получателю.
  const FILE_TUNNEL_TICKET_BYTES = 32;
  const FILE_TUNNEL_CHUNK = 48 * 1024;
  const FILE_TUNNEL_PAUSE = 4 * 1024 * 1024;
  const fileTunnelTasks = new Map();
  // Файлы, выбранные в браузере или на смартфоне: лежат только в памяти
  // страницы, пока окно открыто, и уходят получателю кусками через туннель
  // комнаты. Ни на диск хоста, ни в uploads они не попадают.
  const fileTunnelBlobs = new Map();
  // Тикеты, по которым сервер уже закрыл передачу (file_stop): чтение
  // останавливается тихо, без «file_error» и без тоста об ошибке.
  const fileTunnelCancels = new Set();

  function tunnelTicketBytes(ticket) {
    const text = String(ticket || "").slice(0, FILE_TUNNEL_TICKET_BYTES);
    const bytes = new Uint8Array(FILE_TUNNEL_TICKET_BYTES).fill(0x20);
    for (let index = 0; index < text.length; index += 1) {
      bytes[index] = text.charCodeAt(index) & 0xff;
    }
    return bytes;
  }

  function socketCanSend(limit) {
    return Boolean(state.ws) && state.ws.readyState === WebSocket.OPEN
      ? state.ws.bufferedAmount <= limit
      : false;
  }

  // Ждём, пока сокет отправит накопленное: иначе большой файл раздувает
  // буфер браузера и «съедает» память окна.
  function waitSocketRoom(limit) {
    return new Promise((resolve) => {
      const started = Date.now();
      const check = () => {
        if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
          resolve(false);
          return;
        }
        if (socketCanSend(limit)) {
          resolve(true);
          return;
        }
        if (Date.now() - started > 60000) {
          resolve(false);
          return;
        }
        window.setTimeout(check, 25);
      };
      check();
    });
  }

  // Файл, выбранный в браузере/на смартфоне, кладём в память страницы:
  // получатель заберёт его куски через file_need, как только нажмёт «Скачать».
  function rememberShareBlob(fileId, blob) {
    const key = String(fileId || "").trim();
    if (!key || !blob) {
      return false;
    }
    fileTunnelBlobs.set(key, blob);
    return true;
  }

  function stopFileTunnel(message) {
    const ticket = String((message && message.ticket) || "");
    if (!ticket) {
      return;
    }
    // Сервер закрыл передачу (получатель скачал файл или вышел) — тихо
    // прекращаем чтение, без тоста об ошибке.
    fileTunnelCancels.add(ticket);
  }

  async function serveFileTunnel(message) {
    const ticket = String(message.ticket || "");
    const fileId = String(message.fileId || "");
    if (!ticket || !fileId || fileTunnelTasks.has(ticket)) {
      return;
    }
    const task = (async () => {
      const offset = Math.max(0, Number(message.offset) || 0);
      const limit = Math.max(0, Number(message.length) || 0);
      const blob = fileTunnelBlobs.get(fileId) || null;
      let reader = null;
      let sent = 0;
      const cancelled = () => fileTunnelCancels.has(ticket);
      const ticketBytes = tunnelTicketBytes(ticket);
      const sendChunk = async (piece) => {
        if (!piece || !piece.length) {
          return;
        }
        if (!(await waitSocketRoom(FILE_TUNNEL_PAUSE))) {
          throw new Error("соединение с комнатой закрыто");
        }
        const frame = new Uint8Array(ticketBytes.length + piece.length);
        frame.set(ticketBytes, 0);
        frame.set(piece, ticketBytes.length);
        state.ws.send(frame);
        sent += piece.length;
      };
      try {
        if (blob) {
          // Файл из памяти страницы: режем Blob на куски и шлём кадрами.
          // На диск не пишется ничего — ни у отправителя, ни у хоста.
          const total = Number(blob.size) || 0;
          const start = Math.min(offset, total);
          const end = limit ? Math.min(total, start + limit) : total;
          for (let position = start; position < end; position += FILE_TUNNEL_CHUNK) {
            if (cancelled()) {
              return;
            }
            const part = blob.slice(
              position,
              Math.min(end, position + FILE_TUNNEL_CHUNK)
            );
            const data = new Uint8Array(await part.arrayBuffer());
            await sendChunk(data);
          }
        } else {
          // Файл лежит на ЭТОМ компьютере, поэтому читаем его с локального
          // сервера (window.location.origin), а не по roomBase — roomBase у
          // отправителя ведёт на сервер комнаты (хоста), где этого файла нет:
          // fetch уходил бы по кругу и сервер отвечал 502 «Сервер комнаты не
          // смог получить файл».
          const url = new URL(
            `/api/files/${encodeURIComponent(fileId)}/content`,
            window.location.origin
          ).href;
          const headers = offset > 0 ? { Range: `bytes=${offset}-` } : {};
          const response = await fetch(url, { headers, cache: "no-store" });
          if (!response.ok || !response.body) {
            throw new Error(`HTTP ${response.status}`);
          }
          reader = response.body.getReader();
          let done = false;
          while (!done && !cancelled()) {
            const step = await reader.read();
            if (step.done) {
              done = true;
              break;
            }
            const chunk = step.value;
            if (!chunk || !chunk.length) {
              continue;
            }
            let start = 0;
            while (start < chunk.length) {
              if (limit && sent >= limit) {
                break;
              }
              const room = limit ? limit - sent : chunk.length;
              const take = Math.min(FILE_TUNNEL_CHUNK, chunk.length - start, room);
              await sendChunk(chunk.subarray(start, start + take));
              start += take;
            }
            if (limit && sent >= limit) {
              break;
            }
          }
        }
        if (!cancelled()) {
          sendSignal({ type: "file_end", ticket });
        }
      } catch (error) {
        if (!cancelled()) {
          const reason = String((error && error.message) || error || "ошибка");
          sendSignal({ type: "file_error", ticket, error: reason });
          showToast(`Не удалось отдать файл через сервер: ${reason}`);
        }
      } finally {
        fileTunnelTasks.delete(ticket);
        fileTunnelCancels.delete(ticket);
        if (reader) {
          try {
            await reader.cancel();
          } catch (error) {
            /* поток уже закрыт */
          }
        }
      }
    })();
    fileTunnelTasks.set(ticket, task);
  }

  function handleSignal(message) {
    switch (message.type) {
      case "welcome":
        onWelcome(message);
        break;
      case "peer-joined":
        onPeerJoined(message);
        break;
      case "peer-left":
        onPeerLeft(message);
        break;
      case "peer-renamed":
        onPeerRenamed(message);
        break;
      case "peer-avatar":
        onPeerAvatar(message);
        break;
      case "room-full":
        onRoomFull(message);
        break;
      case "description":
        onDescription(message);
        break;
      case "ice":
        onIceCandidate(message);
        break;
      case "media-state":
        onMediaState(message);
        break;
      case "chat":
        onChatMessage(message).catch(() => {
          /* расшифровка не удалась — сообщение просто не показываем */
        });
        break;
      case "kicked":
      case "banned":
        onKicked(message);
        break;
      case "file":
        onFileMessage(message);
        break;
      case "image":
        // Картинка из буфера/скриншот: байты лежат в памяти сервера комнаты,
        // здесь приходит только объявление с imageId.
        onImageMessage(message);
        break;
      case "file_need":
        // Сервер просит файл: порты этого компьютера закрыты снаружи, и
        // файл пойдёт потоком через сокет комнаты (см. serveFileTunnel).
        serveFileTunnel(message).catch(() => {
          /* ошибку уже показали внутри serveFileTunnel */
        });
        break;
      case "file_stop":
        // Сервер закрыл передачу: получатель уже получил файл или ушёл.
        // Отправитель тихо прекращает чтение — ошибок в чате не показываем.
        stopFileTunnel(message);
        break;
      case "games-tables":
        onGamesTables(message);
        break;
      case "game-table":
        onGameTable(message);
        break;
      case "cinema_load":
        onCinemaLoad(message);
        break;
      case "cinema_sync":
        onCinemaSync(message);
        break;
      case "cinema_stop":
        onCinemaStop(message);
        break;
      case "hello-ack":
        if (message.name) {
          applyOwnIdentity(message.name);
        }
        break;
      case "lan_connect":
        onLanConnect(message);
        break;
      case "lan_ip":
        onLanIp(message);
        break;
      case "host":
        // Сервер сообщает, кто создатель комнаты (бейдж «Хост» у всех).
        state.hostId = String(message.peerId || "");
        updateHostBadges();
        updateBansUi();
        break;
      case "lan_state":
        onLanState(message);
        break;
      case "perf":
        onPerfMessage(message);
        break;
      case "leave":
        if (message.from) {
          onPeerLeft({ peerId: message.from });
        }
        break;
      default:
        break;
    }
  }

  function onWelcome(message) {
    state.peerId = message.peerId;
    state.maxPeers = Number(message.maxPeers) || MAX_PEERS;
    state.isHost = Boolean(message.isHost);
    // Роль пришла с сервера: гость кнопку «Друзья» не видит.
    syncEmailRoomButton();
    // Хост передаёт актуальный список iceServers (встроенный STUN хоста первым).
    if (Array.isArray(message.iceServers) && message.iceServers.length) {
      applyServerIceServers(message.iceServers);
    }
    if (message.stun && message.stun.host) {
      state.stunHost = message.stun.host;
      renderStunServers();
    }
    if (message.ipStatus && message.ipStatus.checked) {
      applyIpStatus(message.ipStatus);
      updateUpnpUi();
    }
    state.hostId = String(
      message.hostId || (state.isHost && message.peerId ? message.peerId : "")
    );
    // Роль в комнате известна: у гостя кнопки «Выбрать файл с ПК» нет —
    // фильм с диска включает только хост, иначе сервер не сможет его открыть.
    updateCinemaRoleUi();
    if (message.e2ee && !state.e2eeKey) {
      setChatStatus("Комната защищена паролем — нужен пароль для чтения чата");
    }
    if (message.name) {
      applyOwnIdentity(message.name);
      saveConfig({ last_name: state.name });
    }
    // Аватарка, которую назначил сервер (для режима «Авто»).
    if (avatarIndexValid(normalizeAvatarChoice(message.avatar))) {
      state.avatarIndex = normalizeAvatarChoice(message.avatar);
      applyOwnAvatar();
    }
    const peers = Array.isArray(message.peers) ? message.peers : [];
    peers.forEach((info) => {
      if (info && info.id) {
        const peer = createPeer(
          { id: info.id, name: info.name, avatar: info.avatar },
          false
        );
        if (peer && info.media) {
          // Сервер помнит последнее media-state: перезашедший участник сразу
          // видит, что у соседа уже идёт демонстрация экрана.
          applyPeerMediaState(peer, info.media);
        }
      }
    });
    updateGridCount();
    updateRoomStatus();
    if (message.cinema && message.cinema.url) {
      state.cinemaPending = {
        type: "cinema_load",
        source: {
          kind: message.cinema.kind || "video",
          provider: message.cinema.provider || "",
          fileId: message.cinema.fileId || "",
          url: message.cinema.url,
          ctx: String(message.cinema.ctx || ""),
          title: message.cinema.title || "Видео",
        },
        time: Number(message.cinema.time) || 0,
        paused: Boolean(message.cinema.paused),
        fromName: cleanName(message.cinema.fromName),
        from: message.cinema.fromId || null,
      };
      showToast(
        `В кинозале: «${message.cinema.title || "видео"}» — нажмите «Кинозал», чтобы присоединиться`
      );
    }
    if (
      message.cinema &&
      message.cinema.url &&
      (message.cinema.provider === "internet" || message.cinema.provider === "room")
    ) {
      // Потоком и фильмом участника управляет только ведущий — его id в welcome.
      state.cinemaLeaderId = message.cinema.fromId || null;
      state.cinemaLeaderName = cleanName(message.cinema.fromName);
    }
    // Виртуальная LAN: адреса участников и адрес координатора хоста.
    state.lanIps = {};
    if (message.lanIps && typeof message.lanIps === "object") {
      applyLanIps(message.lanIps);
    }
    state.lanInfo = Object.assign({}, state.lanInfo || {}, {
      room: message.lan && typeof message.lan === "object" ? message.lan : {},
    });
    updateLanUi();
    updateHostBadges();
    // Хост сразу подтягивает список банов, гость кнопку не видит.
    refreshBans(true);
    // Автономный кинозал превратился в комнату: фильм, который смотрели без
    // комнаты, объявляется участникам как общий просмотр.
    if (state.cinemaSolo) {
      exitCinemaSolo();
      const handoverSource = state.cinemaSource || {};
      state.cinemaLeaderId = state.peerId || null;
      state.cinemaLeaderName = state.name;
      if (handoverSource.url) {
        const video = ui.cinemaVideo;
        const time = video ? cinemaGlobalTime() : 0;
        const paused = video ? Boolean(video.paused) : false;
        sendCinemaMessage({
          type: "cinema_load",
          source: {
            kind: handoverSource.kind || "video",
            provider: handoverSource.provider || "",
            fileId: handoverSource.fileId || "",
            url: handoverSource.url,
            link: handoverSource.link || "",
            ctx: String(handoverSource.ctx || ""),
            title: handoverSource.title,
            transcode: Boolean(handoverSource.transcode),
            duration: Number(handoverSource.duration) || 0,
            audio: Math.max(0, Number(handoverSource.audio) || 0),
            audioTracks: Array.isArray(handoverSource.audioTracks)
              ? handoverSource.audioTracks
              : [],
            subtitleTracks: Array.isArray(handoverSource.subtitleTracks)
              ? handoverSource.subtitleTracks
              : [],
          },
          time,
          paused,
        });
        startCinemaHeartbeat();
        setCinemaStatus(
          `Смотрят все: «${handoverSource.title}». Пауза и перемотка синхронны у участников.`
        );
      }
    }
  }
  function onPeerJoined(message) {
    if (!message.peerId || message.peerId === state.peerId) {
      return;
    }
    const peer = createPeer(
      { id: message.peerId, name: message.name, avatar: message.avatar },
      true
    );
    if (peer) {
      playJoinSound();
      showToast(`${cleanName(peer.name)} подключился(ась) к комнате`);
      sendOffer(peer);
      if (state.screenOn || state.screenAudioTrack) {
        // Новый или перезашедший участник сразу узнаёт про демонстрацию:
        // плитка получает метку «экран», а ontrack — id потока экрана.
        sendMediaState();
      }
      if (state.perf.active) {
        // Новый сосед должен узнать про экономию сразу: иначе он кодировал бы
        // видео в полном качестве до следующего переключения режима.
        perfSendState();
      }
    }
    updateRoomStatus();
  }

  function onPeerLeft(message) {
    const id = message.peerId;
    if (!id) {
      return;
    }
    const peer = state.peers.get(id);
    const name = peer ? cleanName(peer.name) : "Участник";
    dropPeer(id);
    if (peer) {
      showToast(`${name} покинул(а) комнату`);
    }
    updateRoomStatus();
  }

  function onPeerRenamed(message) {
    const peer = state.peers.get(message.peerId);
    if (!peer) {
      return;
    }
    const previous = cleanName(peer.name);
    peer.name = cleanName(message.name);
    updatePeerCard(peer);
    updateRoomStatus();
    if (previous !== peer.name) {
      showToast(`${previous} теперь «${peer.name}»`);
    }
  }

  // Аватарку участник сменил прямо в комнате: обновляем значок у имени.
  function onPeerAvatar(message) {
    const peer = state.peers.get(message.peerId);
    if (!peer) {
      return;
    }
    const next = normalizeAvatarChoice(message.avatar);
    if (!avatarIndexValid(next) || peer.avatar === next) {
      return;
    }
    peer.avatar = next;
    updatePeerCard(peer);
  }

  function onRoomFull(message) {
    const limit = Number(message.maxPeers) || MAX_PEERS;
    showToast(t("В комнате уже {n} участников — попробуйте позже", { n: limit }));
    endCall({ silent: true, keepOverlay: false });

    setStatus(t("Комната заполнена ({n} участников)", { n: limit }), "warn");
  }

  function onKicked(message) {
    const text = String((message && message.message) || "").trim();
    const banned = Boolean(message && message.banned);
    showToast(
      t(text) || (banned ? t("Хост забанил вас в комнате") : t("Вас удалили из комнаты"))
    );
    endCall({ silent: true });
  }

  // Применяет cam/mic/screen и метаданные экрана к карточке участника.
  // Используется и живым media-state, и снимком из welcome при перезаходе.
  function applyPeerMediaState(peer, data) {
    if (!peer || !data || typeof data !== "object") {
      return;
    }
    if (typeof data.cam === "boolean") {
      peer.camOn = data.cam;
    }
    if (typeof data.mic === "boolean") {
      peer.micOn = data.mic;
    }
    if (typeof data.screen === "boolean") {
      peer.screenOn = data.screen;
      if (!data.screen) {
        peer.screenStream = null;
      }
    }
    const screenId = typeof data.screenId === "string" ? data.screenId : "";
    peer.screenId = peer.screenOn ? screenId : "";
    peer.screenAudio = Boolean(peer.screenOn && data.screenAudio);
    if (peer.screenOn && !peer.screenStream && peer.screenId && peer.remoteStream) {
      // Медиа пришло раньше состояния: первый поток уже лежит в remoteStream,
      // его id совпадает с screenId — значит это и есть демонстрация.
      if (peer.remoteStream.id === peer.screenId) {
        peer.screenStream = peer.remoteStream;
      }
    }
    if (typeof data.name === "string" && cleanName(data.name)) {
      peer.name = cleanName(data.name);
    }
    updatePeerCard(peer);
    if (peer.screenOn && peer.screenStream) {
      // Поток экрана уже пришёл раньше состояния — сразу показываем окно,
      // если пользователь смотрел именно этого участника.
      if (state.stageId === peer.id) {
        openStage(peer);
      }
    }
  }

  function onMediaState(message) {
    const peer = state.peers.get(message.from || message.peerId);
    if (!peer) {
      return;
    }
    applyPeerMediaState(peer, message);
  }

  async function onDescription(message) {
    const from = message.from;
    const description = message.description;
    if (!from || !description) {
      return;
    }
    const peer = ensurePeer(from, message.fromName);
    if (!peer) {
      return;
    }
    try {
      if (description.type === "offer" && peer.pc.signalingState === "have-local-offer") {
        try {
          await peer.pc.setLocalDescription({ type: "rollback" });
        } catch (rollbackError) {
          /* откат недоступен — продолжаем */
        }
      }
      await peer.pc.setRemoteDescription(new RTCSessionDescription(description));
      await flushPeerIce(peer);
      if (description.type === "offer") {
        const answer = await peer.pc.createAnswer();
        await peer.pc.setLocalDescription(answer);
        sendSignal({
          type: "description",
          to: peer.id,
          description: peer.pc.localDescription,
        });
      }
    } catch (error) {
      showToast("Не удалось согласовать соединение с участником");
    }
  }

  async function onIceCandidate(message) {
    const from = message.from;
    if (!from || !message.candidate) {
      return;
    }
    const peer = ensurePeer(from, message.fromName);
    if (!peer) {
      return;
    }
    if (!peer.pc.remoteDescription) {
      peer.pendingIce.push(message.candidate);
      return;
    }
    try {
      await peer.pc.addIceCandidate(new RTCIceCandidate(message.candidate));
    } catch (error) {
      /* устаревший кандидат — игнорируем */
    }
  }

  async function flushPeerIce(peer) {
    if (peer.pendingIce.length === 0) {
      return;
    }
    const pending = peer.pendingIce.slice();
    peer.pendingIce.length = 0;
    for (const candidate of pending) {
      try {
        await peer.pc.addIceCandidate(new RTCIceCandidate(candidate));
      } catch (error) {
        /* устаревший кандидат — игнорируем */
      }
    }
  }

  function ensurePeer(id, name, avatar) {
    const existing = state.peers.get(id);
    const nextAvatar = normalizeAvatarChoice(avatar);
    if (existing) {
      let changed = false;
      if (name) {
        const clean = cleanName(name);
        if (clean !== existing.name) {
          existing.name = clean;
          changed = true;
        }
      }
      if (avatarIndexValid(nextAvatar) && nextAvatar !== existing.avatar) {
        existing.avatar = nextAvatar;
        changed = true;
      }
      if (changed) {
        updatePeerCard(existing);
      }
      return existing;
    }
    return createPeer({ id, name, avatar }, false);
  }
  function createPeer(info, initiator) {
    const id = info && info.id;
    if (!id) {
      return null;
    }
    const existing = state.peers.get(id);
    if (existing) {
      return existing;
    }
    const pc = new RTCPeerConnection(RTC_CONFIG);
    const peer = {
      id,
      name: cleanName(info.name),
      // Номер аватарки, назначенный сервером комнаты (0..7) или null.
      avatar: avatarIndexValid(normalizeAvatarChoice(info.avatar))
        ? normalizeAvatarChoice(info.avatar)
        : null,
      pc,
      initiator: Boolean(initiator),
      status: "connecting",
      camOn: true,
      micOn: true,
      screenOn: false,
      remoteStream: null,
      // Поток демонстрации экрана и его id: нужны, чтобы отличить экран от
      // камеры и пережить повторное согласование при входе нового участника.
      screenStream: null,
      screenId: "",
      screenAudio: false,
      pendingIce: [],
      card: null,
      video: null,
      audioEls: new Map(),
      micSender: null,
      screenAudioSender: null,
      cinemaVideoSender: null,
      cinemaAudioSender: null,
      iceRestarts: 0,
      speakDot: null,
      mutedBadge: null,
      audioBtn: null,
    };
    state.peers.set(id, peer);
    createPeerCard(peer);

    // Демонстрация экрана уже идёт: её видео-трек обязан попасть в новое
    // соединение ДО offer. Раньше экран добавлялся только внутри цикла по
    // localStream, поэтому участник, перезашедший в комнату, у демонстрирующего
    // без камеры (или вовсе без локального потока) оставался без картинки.
    const screenVideo =
      state.screenOn && state.screenStream
        ? state.screenStream.getVideoTracks()[0] || null
        : null;
    const screenLive = Boolean(screenVideo && screenVideo.readyState === "live");
    if (screenLive) {
      try {
        pc.addTrack(screenVideo, state.screenStream);
      } catch (error) {
        /* трек уже добавлен */
      }
    }
    if (state.localStream) {
      state.localStream.getTracks().forEach((track) => {
        if (track.kind === "audio") {
          if (peer.micSender) {
            return;
          }
          try {
            peer.micSender = pc.addTrack(track, state.localStream);
          } catch (error) {
            /* трек уже добавлен */
          }
          return;
        }
        // Экран заменяет камеру: второй видеотрек в SDP не нужен.
        if (screenLive) {
          return;
        }
        try {
          pc.addTrack(track, state.localStream);
        } catch (error) {
          /* трек уже добавлен */
        }
      });
    }
    if (
      state.screenOn &&
      screenAudioSendTrack()
    ) {
      // Системный звук демонстрации идёт отдельным сендером: голос остаётся
      // в своём, поэтому мьют микрофона его не глушит. Отправляем захваченную
      // дорожку как есть, без вычитания голосов.
      const sendTrack = screenAudioSendTrack();
      try {
        peer.screenAudioSender = pc.addTrack(
          sendTrack,
          state.screenStream || new MediaStream([sendTrack])
        );
      } catch (error) {
        /* трек уже добавлен */
      }
    }
    if (peer.micSender && state.micOn === false) {
      peer.micSender.replaceTrack(null).catch(() => {});
    }
    applyScreenEncoding(peer);

    pc.addEventListener("icecandidate", (event) => {
      if (!event.candidate) {
        return;
      }
      sendSignal({ type: "ice", to: id, candidate: event.candidate });
    });

    pc.addEventListener("track", (event) => {
      const incoming = event.streams && event.streams[0];
      // Поток демонстрации экрана узнаём по id из media-state. Даже если
      // состояние пришло раньше медиа (или наоборот), экранный трек не должен
      // теряться и затираться потоком камеры при повторном согласовании.
      if (incoming && peer.screenId && incoming.id === peer.screenId) {
        peer.screenStream = incoming;
        peer.screenOn = true;
      }
      if (!peer.remoteStream) {
        peer.remoteStream = incoming || new MediaStream();
      }
      if (incoming && incoming !== peer.remoteStream) {
        incoming.getTracks().forEach((track) => {
          if (!peer.remoteStream.getTracks().includes(track)) {
            peer.remoteStream.addTrack(track);
          }
        });
      }
      if (!incoming && !peer.remoteStream.getTracks().includes(event.track)) {
        peer.remoteStream.addTrack(event.track);
      }
      if (event.track.kind === "audio") {
        // Входящий звук (в том числе системный звук демонстрации) не глушим.
        try {
          event.track.enabled = true;
        } catch (error) {
          /* трек уже закрыт */
        }
        attachRemoteTrackAudio(peer, event.track);
        attachRemoteAudio(peer, peer.remoteStream);
      }
      restartAnalyser(peer.id, peer.remoteStream);
      if (peer.screenOn && state.stageId === peer.id) {
        // Окно просмотра экрана этого участника уже открыто — подхватываем
        // новый поток без действий пользователя.
        openStage(peer);
      }
      updatePeerCard(peer);
    });

    pc.addEventListener("connectionstatechange", () => {
      if (pc.connectionState === "connected") {
        peer.status = "connected";
        peer.iceRestarts = 0;
        updatePeerCard(peer);
        updateRoomStatus();
        if (peer.remoteStream) {
          attachRemoteAudio(peer, peer.remoteStream);
        }
      } else if (pc.connectionState === "failed") {
        // Соединение могло сорваться из-за гонки offer/answer или смены сети:
        // сначала пробуем перезапустить ICE и только потом показываем ошибку.
        if (restartPeerIce(peer)) {
          return;
        }
        peer.status = "failed";
        updatePeerCard(peer);
        showToast(`Связь с ${peer.name} прервалась`);
      } else if (pc.connectionState === "disconnected") {
        peer.status = "connecting";
        updatePeerCard(peer);
      }
    });

    updateGridCount();
    return peer;
  }

  // Перезапуск ICE: до двух попыток на участника, затем показываем ошибку связи.
  const ICE_RESTART_LIMIT = 2;

  function restartPeerIce(peer) {
    if (!peer || !peer.pc) {
      return false;
    }
    const attempts = Number(peer.iceRestarts) || 0;
    if (attempts >= ICE_RESTART_LIMIT) {
      return false;
    }
    peer.iceRestarts = attempts + 1;
    peer.status = "connecting";
    updatePeerCard(peer);
    try {
      if (typeof peer.pc.restartIce === "function") {
        peer.pc.restartIce();
      }
    } catch (error) {
      /* браузер не умеет перезапуск ICE — уйдёт обычный offer */
    }
    sendOffer(peer);
    return true;
  }

  async function sendOffer(peer) {
    if (!peer || !peer.pc) {
      return;
    }
    try {
      if (peer.pc.signalingState !== "stable") {
        return;
      }
      const offer = await peer.pc.createOffer();
      if (peer.pc.signalingState !== "stable") {
        return;
      }
      await peer.pc.setLocalDescription(offer);
      sendSignal({
        type: "description",
        to: peer.id,
        description: peer.pc.localDescription,
      });
    } catch (error) {
      showToast(`Не удалось начать соединение с ${peer.name}`);
    }
  }

  function dropPeer(id) {
    const peer = state.peers.get(id);
    if (!peer) {
      return;
    }
    state.peers.delete(id);
    stopAnalyser(id);
    state.speakingUntil.delete(id);
    if (state.stageId === id) {
      closeStage();
    }
    detachRemoteAudio(peer);
    // Старые потоки и id демонстрации экрана не должны переживать выход из
    // комнаты: при перезаходе создаются новые соединения и новые id потоков.
    if (peer.video) {
      peer.video.srcObject = null;
    }
    peer.screenId = "";
    peer.screenStream = null;
    if (peer.remoteStream) {
      try {
        peer.remoteStream.getTracks().forEach((track) => track.stop());
      } catch (error) {
        /* уже остановлены */
      }
    }
    peer.remoteStream = null;
    try {
      peer.pc.close();
    } catch (error) {
      /* уже закрыт */
    }
    removePeerCard(peer);
    state.mutedPeers.delete(id);
    updateGridCount();
  }

  function closeAllPeers() {
    peerList().forEach((peer) => dropPeer(peer.id));
  }
  // -------------------------- Демонстрация экрана --------------------------- //
  function updateScreenButton() {
    if (ui.screenBtn) {
      ui.screenBtn.classList.toggle("is-active", state.screenOn);
      ui.screenBtn.title = state.screenOn
        ? "Остановить демонстрацию экрана (S)"
        : "Демонстрация экрана (S)";
    }
    if (ui.screenCaption) {
      ui.screenCaption.textContent = state.screenOn ? "Стоп экран" : "Экран";
    }
  }

  async function toggleScreenShare() {
    if (state.screenOn) {
      await stopScreenShare();
      return;
    }
    await startScreenShare();
  }

  function findSender(peer, kind) {
    if (!peer || !peer.pc) {
      return null;
    }
    return (
      peer.pc
        .getSenders()
        .find((sender) => sender.track && sender.track.kind === kind) || null
    );
  }

  function micTrackOfLocal() {
    return state.localStream ? state.localStream.getAudioTracks()[0] || null : null;
  }

  // Системный звук демонстрации держим отдельным сендером: микрофон остаётся
  // в своём, поэтому мьют микрофона не глушит звук экрана и наоборот.
  function setScreenAudioSender(peer, screenAudioTrack, screenStream) {
    if (!peer || !peer.pc) {
      return null;
    }
    if (screenAudioTrack && screenAudioTrack.readyState === "live") {
      if (peer.screenAudioSender) {
        peer.screenAudioSender
          .replaceTrack(screenAudioTrack)
          .catch(() => {});
        return peer.screenAudioSender;
      }
      try {
        peer.screenAudioSender = peer.pc.addTrack(
          screenAudioTrack,
          screenStream || new MediaStream([screenAudioTrack])
        );
      } catch (error) {
        peer.screenAudioSender = null;
      }
      return peer.screenAudioSender;
    }
    const sender = peer.screenAudioSender;
    peer.screenAudioSender = null;
    if (sender) {
      try {
        peer.pc.removeTrack(sender);
      } catch (error) {
        /* отправитель уже удалён */
      }
    }
    return null;
  }

  function renegotiatePeer(peer, attempt) {
    const tries = typeof attempt === "number" ? attempt : 0;
    if (!peer || !peer.pc) {
      return;
    }
    if (peer.pc.signalingState === "stable") {
      sendOffer(peer);
      return;
    }
    if (tries >= 6) {
      return;
    }
    window.setTimeout(() => renegotiatePeer(peer, tries + 1), 700);
  }

  function renegotiatePeers() {
    peerList().forEach((peer) => renegotiatePeer(peer, 0));
  }

  async function applyScreenTracks(videoTrack, screenAudioTrack, screenStream) {
    const tasks = [];
    for (const peer of peerList()) {
      const pc = peer.pc;
      if (!pc || pc.signalingState === "closed") {
        continue;
      }
      const videoSender = findSender(peer, "video");
      if (videoSender) {
        tasks.push(videoSender.replaceTrack(videoTrack).catch(() => {}));
      } else {
        try {
          pc.addTrack(videoTrack, screenStream);
        } catch (error) {
          /* соединение уже закрыто */
        }
      }
      // Системный звук — отдельный сендер, голос остаётся нетронутым.
      if (screenAudioTrack && screenAudioTrack.readyState === "live") {
        const sender = setScreenAudioSender(peer, screenAudioTrack, screenStream);
        if (sender && sender.track !== screenAudioTrack) {
          tasks.push(sender.replaceTrack(screenAudioTrack).catch(() => {}));
        }
      }
      const micSender = ensureMicSender(peer);
      if (micSender && state.micOn === false) {
        tasks.push(micSender.replaceTrack(null).catch(() => {}));
      }
    }
    await Promise.all(tasks);
    applyScreenEncodingAll();
    renegotiatePeers();
  }

  // Параметры трансляции экрана: 1080p30, системный звук и битрейт под 2.5 Мбит/с.
  const SCREEN_MAX_BITRATE = 2500000;
  const SCREEN_MAX_FRAMERATE = 30;

  function describeMediaError(error) {
    if (!error) {
      return "неизвестная ошибка";
    }
    if (error.name === "NotFoundError") {
      return "устройство не найдено";
    }
    if (error.name === "NotReadableError") {
      return "устройство занято другим приложением";
    }
    if (error.name === "OverconstrainedError") {
      return "неподдерживаемое разрешение";
    }
    return String(error.message || error.name || error);
  }

  // Запрос экрана: сначала со звуком (включая системный), затем запасные варианты.
  async function requestScreenStream() {
    const video = {
      frameRate: { ideal: 30, max: 60 },
      width: { ideal: 1920 },
      height: { ideal: 1080 },
    };
    // Chromium/WebView2 добавляет аудиодорожку системного звука, когда в
    // constraints есть audio (systemAudio: "include" / audio: true), а в
    // диалоге выбора источника отмечено «Поделиться системным звуком».
    // Legacy-форма с chromeMediaSource: 'desktop' оставлена последней: в новых
    // движках она приводит к TypeError, но нужна старым Chromium.
    const attempts = [
      {
        video,
        // suppressLocalAudioPlayback здесь намеренно НЕ ставим: с ним Chromium
        // перестаёт проигрывать захваченный звук вкладки локально, и ведущий
        // (а он делится звуком!) не слышит то, что демонстрирует. Звук идёт в
        // трансляцию как есть, без вычитания голосов.
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
          // Дубликат для ранних сборок Chromium, читавших systemAudio
          // внутри audio (актуальные читают его на верхнем уровне).
          systemAudio: "include",
        },
        systemAudio: "include",
      },
      // Старый WebView2/браузер может отклонить незнакомые параметры аудио —
      // тогда повторяем захват с простым audio: true (без подавления).
      { video, audio: true },
      {
        video,
        audio: {
          mandatory: {
            chromeMediaSource: "desktop",
            echoCancellation: false,
            noiseSuppression: false,
            autoGainControl: false,
          },
        },
      },
      { video, audio: false },
    ];
    let lastError = null;
    for (const constraints of attempts) {
      try {
        return await navigator.mediaDevices.getDisplayMedia(constraints);
      } catch (error) {
        lastError = error;
        const retryable =
          !error ||
          error.name === "TypeError" ||
          error.name === "NotSupportedError" ||
          error.name === "OverconstrainedError";
        if (!retryable) {
          throw error;
        }
      }
    }
    throw lastError || new Error("Не удалось захватить экран");
  }

  // ------------------ Очистка звука экрана от голосов ---------------------- //
  // Вычитатель голосов (AudioWorklet "garnyds-screen-mix") из трансляции
  // убран: захваченный системный звук уходит участникам как есть, иначе
  // «глушилка» резала и полезный звук. Код оставлен только для диагностики
  // (screenAudioReport и window.GarnyDS), в отправке он не участвует.
  const SCREEN_CLEAN_WORKLET_URL = "/static/screen-audio-worklet.js";
  const SCREEN_CLEAN_WORKLET_NAME = "garnyds-screen-mix";

  function screenCleanerState() {
    if (!state.screenClean) {
      state.screenClean = {
        ready: false,
        ctx: null,
        node: null,
        source: null,
        refBus: null,
        dest: null,
        outTrack: null,
        refs: new Map(),
        timer: 0,
        delayMs: -1,
        coherence: 0,
        suppressed: 0,
        reference: 0,
        error: "",
      };
    }
    return state.screenClean;
  }

  // Копия голосов участников для вычитания: только те дорожки, что реально
  // звучат у ведущего (участник не приглушён, элемент не в mute).
  function screenCleanerSyncRefs() {
    const clean = state.screenClean;
    if (!clean || !clean.ready || !clean.ctx || !clean.refBus) {
      return;
    }
    const wanted = new Map();
    peerList().forEach((peer) => {
      if (isPeerMuted(peer.id)) {
        return;
      }
      peerAudioElements(peer).forEach((entry) => {
        const track = entry.track;
        if (!track || track.kind !== "audio" || track.readyState !== "live") {
          return;
        }
        if (entry.el && entry.el.muted) {
          return;
        }
        if (track.muted) {
          return;
        }
        wanted.set(track.id, track);
      });
    });
    wanted.forEach((track, id) => {
      if (clean.refs.has(id)) {
        return;
      }
      try {
        const src = clean.ctx.createMediaStreamSource(new MediaStream([track]));
        const gain = clean.ctx.createGain();
        gain.gain.value = 1;
        src.connect(gain);
        gain.connect(clean.refBus);
        clean.refs.set(id, { track, src, gain });
      } catch (error) {
        /* дорожка уже недоступна */
      }
    });
    const stale = [];
    clean.refs.forEach((entry, id) => {
      if (!wanted.has(id) || entry.track.readyState !== "live") {
        stale.push(id);
      }
    });
    stale.forEach((id) => {
      const entry = clean.refs.get(id);
      clean.refs.delete(id);
      try {
        entry.src.disconnect();
      } catch (error) {
        /* уже отключён */
      }
      try {
        entry.gain.disconnect();
      } catch (error) {
        /* уже отключён */
      }
    });
    clean.reference = clean.refs.size;
  }

  function screenCleanerStopTimer(clean) {
    if (clean && clean.timer) {
      try {
        window.clearInterval(clean.timer);
      } catch (error) {
        /* таймер уже снят */
      }
      clean.timer = 0;
    }
  }

  // Включает очиститель для захваченного звука. Возвращает дорожку, которую
  // нужно отправлять участникам: очищенную или (если движок не дал Worklet)
  // исходную — тогда поведение остаётся прежним.
  async function startScreenAudioCleaner(rawTrack) {
    const clean = screenCleanerState();
    stopScreenAudioCleaner();
    if (!rawTrack || rawTrack.readyState !== "live") {
      return null;
    }
    let ctx = null;
    try {
      ctx = await ensureAudioContext();
    } catch (error) {
      ctx = null;
    }
    if (!ctx || typeof AudioWorkletNode !== "function" || !ctx.audioWorklet) {
      clean.error = "AudioWorklet недоступен в этом движке";
      return null;
    }
    try {
      if (!state.screenCleanWorklet) {
        await ctx.audioWorklet.addModule(SCREEN_CLEAN_WORKLET_URL);
        state.screenCleanWorklet = true;
      }
      const source = ctx.createMediaStreamSource(new MediaStream([rawTrack]));
      const refBus = ctx.createGain();
      refBus.gain.value = 1;
      const node = new AudioWorkletNode(ctx, SCREEN_CLEAN_WORKLET_NAME, {
        numberOfInputs: 2,
        numberOfOutputs: 1,
        outputChannelCount: [2],
        channelCount: 2,
        channelCountMode: "explicit",
        channelInterpretation: "speakers",
      });
      const dest = ctx.createMediaStreamDestination();
      source.connect(node, 0, 0);
      refBus.connect(node, 0, 1);
      node.connect(dest);
      const outTrack = dest.stream.getAudioTracks()[0] || null;
      if (!outTrack) {
        throw new Error("Нет выходной дорожки очистителя");
      }
      clean.ctx = ctx;
      clean.source = source;
      clean.refBus = refBus;
      clean.node = node;
      clean.dest = dest;
      clean.outTrack = outTrack;
      clean.ready = true;
      clean.error = "";
      clean.delayMs = -1;
      clean.coherence = 0;
      clean.suppressed = 0;
      node.port.onmessage = (event) => {
        const data = event.data || {};
        if (data.type !== "stats") {
          return;
        }
        clean.delayMs = typeof data.delayMs === "number" ? data.delayMs : -1;
        clean.coherence = typeof data.coherence === "number" ? data.coherence : 0;
        clean.suppressed = typeof data.suppressed === "number" ? data.suppressed : 0;
      };
      screenCleanerSyncRefs();
      clean.timer = window.setInterval(screenCleanerSyncRefs, 1000);
      return outTrack;
    } catch (error) {
      clean.error = String((error && error.message) || error || "screen cleaner");
      stopScreenAudioCleaner();
      return null;
    }
  }

  function stopScreenAudioCleaner() {
    const clean = state.screenClean;
    if (!clean) {
      return false;
    }
    const wasActive = Boolean(clean.ready);
    screenCleanerStopTimer(clean);
    clean.ready = false;
    clean.refs.forEach((entry) => {
      try {
        entry.src.disconnect();
      } catch (error) {
        /* уже отключён */
      }
      try {
        entry.gain.disconnect();
      } catch (error) {
        /* уже отключён */
      }
    });
    clean.refs.clear();
    try {
      if (clean.node && clean.node.port) {
        clean.node.port.postMessage({ type: "reset" });
      }
    } catch (error) {
      /* порт уже закрыт */
    }
    try {
      if (clean.source) {
        clean.source.disconnect();
      }
    } catch (error) {
      /* уже отключён */
    }
    try {
      if (clean.refBus) {
        clean.refBus.disconnect();
      }
    } catch (error) {
      /* уже отключён */
    }
    try {
      if (clean.node) {
        clean.node.port.onmessage = null;
        clean.node.disconnect();
      }
    } catch (error) {
      /* уже отключён */
    }
    try {
      if (clean.dest) {
        clean.dest.stream.getTracks().forEach((track) => {
          try {
            track.stop();
          } catch (error) {
            /* уже остановлен */
          }
        });
      }
    } catch (error) {
      /* уже остановлены */
    }
    clean.source = null;
    clean.refBus = null;
    clean.node = null;
    clean.dest = null;
    clean.outTrack = null;
    clean.reference = 0;
    clean.delayMs = -1;
    clean.coherence = 0;
    clean.suppressed = 0;
    return wasActive;
  }

  // Что отправлять участникам как звук демонстрации: очищенную дорожку, а если
  // очиститель не поднялся — исходную захваченную.
  function screenAudioSendTrack() {
    const send = state.screenAudioSendTrack;
    if (send && send.readyState === "live") {
      return send;
    }
    const raw = state.screenAudioTrack;
    return raw && raw.readyState === "live" ? raw : null;
  }
  async function measureScreenAudioLevel(track, durationMs) {
    if (!track || track.readyState !== "live") {
      return null;
    }
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) {
      return null;
    }
    let ctx = null;
    let source = null;
    try {
      ctx = new AudioCtx();
      if (ctx.state === "suspended") {
        await ctx.resume().catch(() => {});
      }
      source = ctx.createMediaStreamSource(new MediaStream([track]));
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);
      const buffer = new Float32Array(analyser.fftSize);
      const deadline = performance.now() + Math.max(300, durationMs || 900);
      let peak = 0;
      while (performance.now() < deadline) {
        analyser.getFloatTimeDomainData(buffer);
        let sum = 0;
        for (let i = 0; i < buffer.length; i += 1) {
          sum += buffer[i] * buffer[i];
        }
        peak = Math.max(peak, Math.sqrt(sum / buffer.length));
        await new Promise((resolve) => window.setTimeout(resolve, 120));
      }
      return Number(peak.toFixed(6));
    } catch (error) {
      return null;
    } finally {
      if (source) {
        try {
          source.disconnect();
        } catch (error) {
          /* уже отключён */
        }
      }
      if (ctx) {
        try {
          await ctx.close();
        } catch (error) {
          /* уже закрыт */
        }
      }
    }
  }

  // Состояние системного звука демонстрации: тишину помечает сам движок
  // (track.muted), если звук не попал в захват.
  function checkScreenAudioState(level) {
    if (typeof level === "number") {
      state.screenAudioLevel = level;
    }
    const track = state.screenAudioTrack;
    if (!state.screenOn || !track) {
      state.screenAudioSilent = false;
      return false;
    }
    state.screenAudioSilent = Boolean(track.muted);
    if (state.screenAudioSilent) {
      showToast(
        "Системный звук не передаётся: при выборе экрана включите «Поделиться системным звуком»"
      );
    }
    return state.screenAudioSilent;
  }

  // Отчёт для диагностики и автотестов: что именно захвачено и слышно ли звук.
  function screenAudioReport() {
    const track = state.screenAudioTrack;
    const video = state.screenStream
      ? state.screenStream.getVideoTracks()[0] || null
      : null;
    let videoSettings = {};
    try {
      videoSettings = video && video.getSettings ? video.getSettings() : {};
    } catch (error) {
      videoSettings = {};
    }
    let audioSettings = {};
    try {
      audioSettings = track && track.getSettings ? track.getSettings() : {};
    } catch (error) {
      audioSettings = {};
    }
    const clean = state.screenClean;
    const send = state.screenAudioSendTrack;
    return {
      screenOn: Boolean(state.screenOn),
      displaySurface: videoSettings.displaySurface || "",
      width: videoSettings.width || 0,
      height: videoSettings.height || 0,
      systemAudio: Boolean(track),
      audioTrack: track
        ? {
            id: track.id,
            label: track.label || "",
            readyState: track.readyState,
            muted: Boolean(track.muted),
            sampleRate: audioSettings.sampleRate || 0,
            channelCount: audioSettings.channelCount || 0,
          }
        : null,
      audioLevel:
        typeof state.screenAudioLevel === "number" ? state.screenAudioLevel : null,
      audioSilent: Boolean(state.screenAudioSilent),
      // Очиститель звука: в отправке он больше не участвует, поля остаются
      // для диагностики: outTrackId/outTrackLive — что реально уходит людям.
      cleaner: {
        active: Boolean(clean && clean.ready),
        worklet: Boolean(state.screenCleanWorklet),
        error: clean ? clean.error || "" : "",
        outTrackId: send ? send.id : "",
        outTrackLive: Boolean(send && send.readyState === "live"),
        cleaned: Boolean(send && track && send.id !== track.id),
        reference: clean ? clean.reference || 0 : 0,
        delayMs: clean ? clean.delayMs : -1,
        coherence: clean ? clean.coherence : 0,
        suppressed: clean ? clean.suppressed : 0,
      },
    };
  }

  // Битрейт и подсказка содержимого для видео-сендера: убирает фризы при показе экрана.
  function applyScreenEncoding(peer) {
    if (!peer || !peer.pc) {
      return;
    }
    const sender = findSender(peer, "video");
    if (!sender || !sender.track || sender.track.kind !== "video") {
      return;
    }
    const track = sender.track;
    const screenTrack =
      state.screenOn && state.screenStream
        ? state.screenStream.getVideoTracks()[0] || null
        : null;
    const isScreen = Boolean(screenTrack && track === screenTrack);
    try {
      track.contentHint = isScreen ? "detail" : "motion";
    } catch (error) {
      /* подсказка необязательна */
    }
    if (typeof sender.getParameters !== "function") {
      return;
    }
    try {
      const params = sender.getParameters();
      if (!params.encodings || !params.encodings.length) {
        params.encodings = [{}];
      }
      const encoding = params.encodings[0];
      encoding.maxBitrate = isScreen ? SCREEN_MAX_BITRATE : 1200000;
      if (isScreen) {
        encoding.maxFramerate = SCREEN_MAX_FRAMERATE;
        params.degradationPreference = "maintain-resolution";
      } else {
        delete encoding.maxFramerate;
        params.degradationPreference = "balanced";
      }
      const applied = sender.setParameters(params);
      if (applied && typeof applied.catch === "function") {
        applied.catch(() => {});
      }
    } catch (error) {
      /* браузер может не поддержать параметры */
    }
  }

  function applyScreenEncodingAll() {
    peerList().forEach(applyScreenEncoding);
  }

  async function startScreenShare() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getDisplayMedia) {
      showToast("Демонстрация экрана недоступна в этом окне");
      return null;
    }
    let stream = null;
    try {
      stream = await requestScreenStream();
    } catch (error) {
      const cancelled =
        error && (error.name === "NotAllowedError" || error.name === "AbortError");
      showToast(
        cancelled
          ? "Демонстрация экрана отменена"
          : "Не удалось захватить экран: " + describeMediaError(error)
      );
      return null;
    }
    const videoTrack = stream.getVideoTracks()[0];
    if (!videoTrack) {
      showToast("Не удалось захватить экран");
      stream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch (error) {
          /* уже остановлен */
        }
      });
      return null;
    }
    state.cameraTrack = state.localStream
      ? state.localStream.getVideoTracks()[0] || null
      : null;
    const systemAudio = stream.getAudioTracks()[0] || null;
    state.screenStream = stream;
    state.screenAudioTrack = systemAudio;
    state.screenAudioLevel = null;
    state.screenAudioSilent = Boolean(systemAudio && systemAudio.muted);
    state.screenOn = true;
    try {
      videoTrack.contentHint = "detail";
    } catch (error) {
      /* подсказка необязательна */
    }
    // Захваченный системный звук отправляем участникам как есть: вычитатель
    // голосов (глушилка) в трансляции больше не применяется.
    state.screenAudioSendTrack = systemAudio || null;
    videoTrack.addEventListener("ended", () => {
      stopScreenShare();
    });
    await applyScreenTracks(videoTrack, state.screenAudioSendTrack, stream);
    if (ui.localVideo) {
      ui.localVideo.srcObject = new MediaStream([videoTrack]);
    }
    state.camOn = false;
    updateScreenButton();
    updateLocalCard();
    sendMediaState();
    showToast(
      systemAudio
        ? "Демонстрация экрана со звуком запущена"
        : "Демонстрация экрана без звука: выберите «Весь экран» и включите «Показывать системный звук»"
    );
    if (systemAudio) {
      // Диалог WebView2 может отдать дорожку без реального звука (галочка
      // «Поделиться системным звуком» не отмечена) — движок помечает её muted.
      const onAudioStateChange = () => checkScreenAudioState();
      systemAudio.addEventListener("mute", onAudioStateChange);
      systemAudio.addEventListener("unmute", onAudioStateChange);
      measureScreenAudioLevel(state.screenAudioSendTrack || systemAudio, 900)
        .then((level) => checkScreenAudioState(level))
        .catch(() => {});
    }
    return videoTrack;
  }

  async function stopScreenShare() {
    if (!state.screenOn && !state.screenStream) {
      return false;
    }
    const stream = state.screenStream;
    const camera = state.cameraTrack;
    state.screenOn = false;
    state.screenStream = null;
    state.screenAudioTrack = null;
    state.screenAudioSendTrack = null;
    state.screenAudioLevel = null;
    state.screenAudioSilent = false;
    state.cameraTrack = null;
    stopScreenAudioCleaner();
    if (stream) {
      stream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch (error) {
          /* уже остановлен */
        }
      });
    }
    const cameraTrack = camera && camera.readyState === "live" ? camera : null;
    const tasks = [];
    for (const peer of peerList()) {
      const pc = peer.pc;
      if (!pc || pc.signalingState === "closed") {
        continue;
      }
      const videoSender = findSender(peer, "video");
      if (videoSender && cameraTrack) {
        tasks.push(videoSender.replaceTrack(cameraTrack).catch(() => {}));
      } else if (videoSender) {
        // Камеры нет (демонстрация шла без неё): сендер с остановленным
        // экранным треком убираем, иначе у зрителей остаётся чёрный кадр.
        try {
          pc.removeTrack(videoSender);
        } catch (error) {
          /* соединение уже закрыто */
        }
      } else if (cameraTrack) {
        try {
          pc.addTrack(
            cameraTrack,
            state.localStream || new MediaStream([cameraTrack])
          );
        } catch (error) {
          /* соединение уже закрыто */
        }
      }
      // Убираем только сендер системного звука — микрофон не трогаем.
      setScreenAudioSender(peer, null, null);
      const micSender = ensureMicSender(peer);
      const micTrack = micTrackOfLocal();
      if (micSender && micTrack) {
        const target = state.micOn === false ? null : micTrack;
        if (micSender.track !== target) {
          tasks.push(micSender.replaceTrack(target).catch(() => {}));
        }
      }
    }
    await Promise.all(tasks);
    if (ui.localVideo) {
      ui.localVideo.srcObject = state.localStream;
    }
    state.camOn = Boolean(cameraTrack && cameraTrack.enabled);
    updateScreenButton();
    updateLocalCard();
    sendMediaState();
    applyScreenEncodingAll();
    renegotiatePeers();
    showToast("Демонстрация экрана остановлена");
    return true;
  }

  // -------------------- Полноэкранный просмотр участника --------------------- //
  function stageTarget(target) {
    if (target === "local") {
      return { id: "local", video: ui.localVideo, name: state.name, mirrored: localMirrored() };
    }
    if (!target) {
      return null;
    }
    return {
      id: target.id,
      video: target.video,
      name: cleanName(target.name),
      mirrored: false,
    };
  }

  function openStage(target) {
    if (!ui.stage || !ui.stageVideo) {
      return;
    }
    if (state.cinemaOpen) {
      closeCinema();
    }
    const info = stageTarget(target);
    if (!info || !info.video || !info.video.srcObject) {
      showToast("Видео этого участника пока недоступно");
      return;
    }
    state.stageId = info.id;
    // Звук сцены не дублируем: он уже играет через <audio> участника.
    ui.stageVideo.muted = true;
    ui.stageVideo.srcObject = info.video.srcObject;
    ui.stage.classList.toggle("is-mirrored", Boolean(info.mirrored));
    if (ui.stageName) {
      ui.stageName.textContent = info.name;
    }
    ui.stage.classList.add("is-visible");
    if (ui.stageClose) {
      ui.stageClose.focus();
    }
    collapseChatForWorkspace();
  }

  // ------------------ Полный экран: окно Windows или браузер ----------------- //
  function desktopFullscreenApi() {
    const api = desktopApi();
    if (
      api &&
      (typeof api.set_fullscreen === "function" ||
        typeof api.toggle_fullscreen === "function")
    ) {
      return api;
    }
    return null;
  }

  function updateFullscreenButton() {
    if (!ui.stage) {
      return;
    }
    const on = Boolean(state.appFullscreen);
    ui.stage.classList.toggle("is-fullscreen", on);
    if (ui.stageFullscreenLabel) {
      ui.stageFullscreenLabel.textContent = on ? "Обычный размер" : "На весь экран";
    }
    if (ui.stageFullscreen) {
      ui.stageFullscreen.title = on ? "Вернуть окно (F)" : "На весь экран (F)";
    }
  }

  async function enterAppFullscreen() {
    if (state.appFullscreen) {
      updateFullscreenButton();
      return true;
    }
    const native = await desktopSetFullscreen(true);
    if (native !== null) {
      state.appFullscreen = native;
      updateFullscreenButton();
      return state.appFullscreen;
    }
    if (document.fullscreenElement) {
      state.appFullscreen = true;
      updateFullscreenButton();
      return true;
    }
    try {
      const element = ui.stage || document.documentElement;
      const request = element.requestFullscreen || element.webkitRequestFullscreen;
      if (request) {
        await request.call(element);
        state.appFullscreen = true;
      }
    } catch (error) {
      showToast("Полноэкранный режим недоступен");
      state.appFullscreen = false;
    }
    updateFullscreenButton();
    return state.appFullscreen;
  }

  async function exitAppFullscreen() {
    if (!state.appFullscreen) {
      updateFullscreenButton();
      return false;
    }
    const native = await desktopSetFullscreen(false);
    if (native !== null) {
      state.appFullscreen = native;
      updateFullscreenButton();
      return state.appFullscreen;
    }
    try {
      if (document.fullscreenElement && document.exitFullscreen) {
        await document.exitFullscreen();
      }
    } catch (error) {
      /* уже вышли */
    }
    state.appFullscreen = false;
    updateFullscreenButton();
    return false;
  }

  async function toggleAppFullscreen() {
    if (state.appFullscreen) {
      return exitAppFullscreen();
    }
    return enterAppFullscreen();
  }

  function closeStage() {
    if (!ui.stage) {
      return;
    }
    ui.stage.classList.remove("is-visible");
    if (ui.stageVideo) {
      ui.stageVideo.srcObject = null;
    }
    state.stageId = null;
    if (state.appFullscreen) {
      exitAppFullscreen();
    } else {
      updateFullscreenButton();
    }
    restoreChatAfterWorkspace();
  }

  function toggleStage(target, withFullscreen) {
    const id = target === "local" ? "local" : target && target.id;
    const fullscreen = withFullscreen !== false;
    if (state.stageId && state.stageId === id) {
      closeStage();
      return;
    }
    openStage(target);
    if (state.stageId && fullscreen) {
      enterAppFullscreen();
    }
  }
  // -------------------------------- Кинозал --------------------------------- //
  const CINEMA_DRIFT_LIMIT = 1.5;
  // Интернет-поток сверяем жёстче: у зрителей нет своего управления.
  const CINEMA_INTERNET_DRIFT_LIMIT = 0.5;
  const CINEMA_CHECK_INTERVAL = 4000;
  const CINEMA_HEARTBEAT_INTERVAL = 2000;
  const CINEMA_SEEK_TIMEOUT = 15000;
  const CINEMA_APPLY_WINDOW = 400;
  // У потока перекодирования нет таймлайна: расхождение больше этого порога
  // лечится новым запуском ffmpeg, меньше — догоняем без перезапуска потока.
  const CINEMA_TRANSCODE_RESYNC = 2.5;
  // Сколько секунд ждём первые кадры потока: не начался — понятная ошибка.
  const CINEMA_BUFFER_TIMEOUT = 10000;
  let cinemaDriftTimer = 0;
  let cinemaHeartbeatTimer = 0;
  let cinemaFlashTimer = 0;
  let cinemaBufferTimer = 0;

  function cinemaTime(value) {
    const total = Math.max(0, Math.floor(Number(value) || 0));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    const pad = (number) => String(number).padStart(2, "0");
    return hours > 0
      ? `${hours}:${pad(minutes)}:${pad(seconds)}`
      : `${minutes}:${pad(seconds)}`;
  }

  function cinemaNameFromUrl(url) {
    try {
      const parsed = new URL(url);
      const tail = decodeURIComponent(
        parsed.pathname.split("/").filter(Boolean).pop() || ""
      );
      return (tail || parsed.hostname || "Видео").slice(0, 80);
    } catch (error) {
      return "";
    }
  }

  function detectCinemaSource(raw) {
    const url = String(raw || "").trim();
    if (!url || !/^https?:\/\//i.test(url)) {
      return null;
    }
    // Любая ссылка — интернет-источник: сервер разберёт её через yt-dlp и
    // отдаст прямой поток, который одинаково играет у всех участников.
    let title = cinemaNameFromUrl(url) || "Видео по ссылке";
    if (/youtu\.?be/i.test(url)) {
      title = "YouTube";
    } else if (/rutube\.ru/i.test(url)) {
      title = "Rutube";
    } else if (/vk(?:video)?\.(?:com|ru)\//i.test(url)) {
      title = "VK Видео";
    }
    return {
      kind: /\.m3u8(?:[?#]|$)/i.test(url) ? "hls" : "video",
      provider: "internet",
      url,
      link: url,
      title,
    };
  }

  function isSameOriginUrl(url) {
    try {
      return new URL(url, window.location.href).origin === window.location.origin;
    } catch (error) {
      return false;
    }
  }

  function cinemaPlayableUrl(url) {
    const value = String(url || "").trim();
    if (!value) {
      return "";
    }
    // Всё, что живёт на другом адресе, идёт через сервер этой страницы:
    // http-ссылки ломает mixed content, а самоподписанный сертификат
    // участника браузер не принимает. Прокси пробрасывает Range (перемотку).
    if (!isSameOriginUrl(value)) {
      return `/api/media/proxy?src=${encodeURIComponent(value)}`;
    }
    return value;
  }

  // Перекодирование (ffmpeg) запускает тот компьютер, где лежит фильм, а не
  // сервер, на котором открыта страница. Хост играет поток со своего адреса,
  // зритель — через свой /api/media/proxy, который тянет поток у сервера
  // комнаты: иначе запрос /api/cinema/stream ушёл бы на сервер зрителя, где
  // файла нет (ответ 404, «network=3», бесконечные повторы).
  function cinemaStreamOwnServer() {
    return !state.roomBase || isSameOriginUrl(roomUrl("/"));
  }

  function setCinemaStatus(text) {
    if (ui.cinemaStatus) {
      ui.cinemaStatus.textContent = text || "";
    }
  }

  // Браузер (WebView2/Chrome) не декодирует MKV, HEVC и AVI: это не сетевая
  // ошибка, поэтому подсказываем про MP4 (H.264), а не «проверьте ссылку».
  function cinemaErrorText(video) {
    const code = Number((video && video.error && video.error.code) || 0);
    const title = String((state.cinemaSource && state.cinemaSource.title) || "");
    if (state.cinemaTranscode && state.cinemaTranscode.active) {
      if (code === 4) {
        if (!cinemaStreamOwnServer()) {
          return (
            "Хост комнаты не смог отдать поток: проверьте, что фильм лежит на " +
            "его компьютере, а ffmpeg.exe — в папке программы."
          );
        }
        return (
          "Сервер не смог отдать поток: проверьте, что фильм лежит на этом " +
          "компьютере, а ffmpeg.exe — в папке программы."
        );
      }
      if (code === 3) {
        return "Ошибка декодирования потока: сервер перекодирует файл, попробуйте перемотать.";
      }
      if (code === 2) {
        return "Поток прервался: файл мог измениться или диск недоступен.";
      }
    }
    if (code === 4 || /\.(mkv|avi|wmv|flv|ts|mov)$/i.test(title)) {
      return (
        "Браузер не воспроизводит этот формат (MKV/HEVC/AVI): " +
        "выберите файл MP4 (H.264)."
      );
    }
    if (code === 2) {
      return "Файл не читается: возможно, он повреждён или ещё копируется.";
    }
    if (code === 3) {
      return "Ошибка декодирования видео: нужен MP4 (H.264).";
    }
    return "Не удалось загрузить видео: проверьте прямую ссылку и доступность потока.";
  }

  // Строка из окна программы в журнал сервера: без неё причина «чёрного
  // экрана» (код ошибки <video>, адрес потока) не видна в garnyds.log.
  function clientLog(message) {
    const text = String(message || "").trim();
    if (!text) {
      return;
    }
    try {
      fetch("/api/client-log", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: text.slice(0, 500) }),
      }).catch(() => null);
    } catch (error) {
      /* журнал недоступен — просмотру это не мешает */
    }
  }

  function describeCinemaVideo(video) {
    const source = state.cinemaSource || {};
    const error = (video && video.error) || {};
    const playUrl = source.url ? cinemaStreamUrl(source) : "";
    return [
      `title=${source.title || "—"}`,
      `url=${source.url || "—"}`,
      `play=${playUrl || "—"}`,
      `code=${Number(error.code) || 0}`,
      `ready=${Number(video && video.readyState) || 0}`,
      `network=${Number(video && video.networkState) || 0}`,
    ].join(" ");
  }

  // Сторож буферизации: источник включён, но первые кадры так и не пошли —
  // спустя 10 секунд показываем понятную ошибку вместо вечного спиннера.
  function stopCinemaBufferWatch() {
    if (cinemaBufferTimer) {
      window.clearTimeout(cinemaBufferTimer);
      cinemaBufferTimer = 0;
    }
  }

  function startCinemaBufferWatch() {
    stopCinemaBufferWatch();
    const video = ui.cinemaVideo;
    if (!video || !state.cinemaSource.url) {
      return;
    }
    cinemaBufferTimer = window.setTimeout(() => {
      if (!state.cinemaSource.url || !video || video.readyState >= 3) {
        return;
      }
      // Окно в фоне (перекрыто другим приложением): браузер мог приостановить
      // воспроизведение — это не ошибка потока, сторож ждёт возврата окна.
      if (document.hidden) {
        startCinemaBufferWatch();
        return;
      }
      if (ui.cinemaWaiting) {
        ui.cinemaWaiting.hidden = true;
      }
      setCinemaStatus(
        "Поток не пошёл за 10 секунд — проверьте ссылку или выберите другой источник."
      );
      clientLog(`кинозал: буферизация > 10 с (${describeCinemaVideo(video)})`);
      showToast("Поток не пошёл — выберите другой вариант/источник");
    }, CINEMA_BUFFER_TIMEOUT);
  }

  function updateCinemaNow() {
    if (!ui.cinemaNow) {
      return;
    }
    const source = state.cinemaSource || {};
    ui.cinemaNow.textContent =
      source.url && source.title ? source.title : "Источник не выбран";
    ui.cinemaNow.title = source.url || "";
  }

  function flashCinema(text) {
    if (!ui.cinemaFlash || !text) {
      return;
    }
    ui.cinemaFlash.textContent = text;
    ui.cinemaFlash.classList.add("is-visible");
    window.clearTimeout(cinemaFlashTimer);
    cinemaFlashTimer = window.setTimeout(() => {
      ui.cinemaFlash.classList.remove("is-visible");
    }, 2800);
  }

  function cinemaAuthor(message) {
    return cleanName((message && (message.fromName || message.name)) || "Участник");
  }

  function describeCinemaAction(message) {
    const author = cinemaAuthor(message);
    const action = String((message && message.action) || "");
    const time = cinemaTime(message && message.time);
    if (action === "pause") {
      return `[${author}] поставил на паузу на ${time}`;
    }
    if (action === "play") {
      return `[${author}] запустил с ${time}`;
    }
    if (action === "seek") {
      return `[${author}] перемотал на ${time}`;
    }
    if (action === "audio") {
      return `[${author}] переключил звук`;
    }
    return `[${author}] управляет просмотром`;
  }
  function cinemaSetClock(time, playing) {
    state.cinemaClock = {
      time: Math.max(0, Number(time) || 0),
      at: Date.now(),
      playing: Boolean(playing),
    };
  }

  function cinemaExpectedTime() {
    const clock = state.cinemaClock;
    if (!clock) {
      return null;
    }
    return clock.time + (clock.playing ? (Date.now() - clock.at) / 1000 : 0);
  }

  function sendCinemaMessage(payload) {
    if (!state.inCall) {
      return false;
    }
    const message = Object.assign(
      { fromName: state.name, from: state.peerId, fromId: state.peerId },
      payload
    );
    return sendSignal(message);
  }

  function destroyCinemaHls() {
    if (state.cinemaHls) {
      try {
        state.cinemaHls.destroy();
      } catch (error) {
        /* плеер уже уничтожен */
      }
      state.cinemaHls = null;
    }
  }

  // hls.js весит 415 КБ и нужен только для HLS-потоков: раньше он грузился
  // вместе со страницей на каждом запуске. Адрес взят из <meta name="hls-src">,
  // подгрузка — при первом HLS-фильме, дальше библиотека живёт в памяти.
  const HLS_SOURCE = (() => {
    const meta = document.querySelector('meta[name="hls-src"]');
    const value = meta ? String(meta.getAttribute("content") || "") : "";
    return value.trim();
  })();
  let hlsLibraryPromise = null;

  function ensureHlsLibrary() {
    if (window.Hls) {
      return Promise.resolve(window.Hls);
    }
    if (hlsLibraryPromise) {
      return hlsLibraryPromise;
    }
    hlsLibraryPromise = new Promise((resolve, reject) => {
      if (!HLS_SOURCE) {
        reject(new Error("адрес hls.js не задан"));
        return;
      }
      const script = document.createElement("script");
      script.src = HLS_SOURCE;
      script.async = true;
      script.onload = () => {
        if (window.Hls) {
          resolve(window.Hls);
        } else {
          reject(new Error("hls.js не инициализировался"));
        }
      };
      script.onerror = () => {
        reject(new Error("hls.js не загрузился"));
      };
      document.head.appendChild(script);
    }).catch((error) => {
      // Неудачную загрузку не кэшируем: следующая попытка начнёт заново.
      hlsLibraryPromise = null;
      throw error;
    });
    return hlsLibraryPromise;
  }

  // Интернет-поток: сервер комнаты сам раздаёт его всем участникам.
  function cinemaIsInternetSource(source) {
    return Boolean(
      source && source.url && String(source.provider || "") === "internet"
    );
  }

  // Кинозал работает и в звонке, и автономно (без комнаты) — фильм для себя.
  function cinemaAvailable() {
    return Boolean(state.inCall || state.cinemaSolo);
  }

  // Фильм идёт: панель кинозала открыта или свёрнута в комнате — тогда
  // просмотр продолжается, а «Кинозал» просто возвращает окно на экран.
  function cinemaFilmOn() {
    return Boolean(
      state.cinemaSource &&
        state.cinemaSource.url &&
        (state.cinemaOpen || state.cinemaMini)
    );
  }

  function cinemaIsLeader() {
    if (state.cinemaSolo) {
      // Без комнаты управляет только тот, кто смотрит.
      return true;
    }
    return Boolean(
      state.cinemaLeaderId &&
        state.peerId &&
        state.cinemaLeaderId === state.peerId
    );
  }

  // Зритель интернет-потока не управляет просмотром: команды ведущего главнее.
  function cinemaIsLockedViewer() {
    return cinemaIsInternetSource(state.cinemaSource) && !cinemaIsLeader();
  }

  // Зритель кинозала: либо смотрит чужой интернет-поток, либо гость комнаты,
  // открывший кинозал в браузере. В автономном кинозале зрителя нет вовсе.
  function cinemaViewerMode() {
    return cinemaIsLockedViewer() || (!roomHost() && !state.cinemaSolo);
  }

  // Защита от эха: удалённое действие не должно рассылаться обратно как своё.
  function cinemaMarkRemoteApply(windowMs) {
    state.cinemaApplyUntil = Date.now() + (Number(windowMs) || CINEMA_APPLY_WINDOW);
  }

  function cinemaRemoteWindowOpen() {
    return Date.now() < (state.cinemaApplyUntil || 0);
  }

  // Фильм с диска включает только хост комнаты: сервер перекодирует файлы
  // своего компьютера, поэтому фильм гостя всё равно не откроется. Гостю
  // остаётся ссылка на видео — она включается у всех участников. В автономном
  // кинозале пользователь сам себе хост, поэтому файл с ПК доступен на десктопе.
  function cinemaCanPickFile() {
    if (state.mobile) {
      return false;
    }
    return state.inCall ? Boolean(state.isHost) : Boolean(state.cinemaSolo);
  }

  function updateCinemaRoleUi() {
    const locked = cinemaIsLockedViewer();
    // Гость, открывший комнату в браузере, фильмом не управляет: у него остаются
    // только просмотр, «На весь экран» и сворачивание кинозала. В автономном
    // кинозале комнаты нет вовсе, поэтому управление остаётся у пользователя.
    const guestViewer = cinemaViewerMode();
    const canPickFile = cinemaCanPickFile();
    if (ui.cinemaSourceWrap) {
      ui.cinemaSourceWrap.hidden = guestViewer;
    }
    if (ui.cinemaNow) {
      ui.cinemaNow.hidden = guestViewer;
    }
    if (ui.cinemaEmpty) {
      ui.cinemaEmpty.textContent = state.cinemaSolo
        ? state.androidShell
          ? "Вставьте ссылку на видео — поток запустится сразу. Пауза и перемотка работают как в обычном плеере."
          : "Вставьте ссылку на видео или выберите файл с ПК — фильм запустится сразу. Пауза и перемотка работают как в обычном плеере."
        : guestViewer
          ? "Хост ещё не включил фильм — ждите начала показа."
          : state.isHost
            ? state.androidShell
              ? "Вставьте ссылку на видео — поток включится у всех участников комнаты. Пауза и перемотка синхронны: управляет тот, кто включил фильм."
              : "Вставьте ссылку на видео или выберите файл с ПК — поток включится у всех участников комнаты. Пауза и перемотка синхронны: управляет тот, кто включил фильм."
            : "Фильм с компьютера включает только хост комнаты. Можно вставить ссылку на видео — она включится у всех участников.";
    }
    const video = ui.cinemaVideo;
    if (video) {
      // У зрителя интернет-потока и у гостя из браузера нет своих паузы и перемотки.
      video.controls = !locked && !guestViewer;
      video.classList.toggle("is-viewer", locked || guestViewer);
    }
    if (ui.cinemaSeek) {
      // Ползунок транскода — тоже управление просмотром.
      ui.cinemaSeek.disabled = locked || guestViewer;
    }
    if (ui.cinemaPanel) {
      // На телефоне нижняя строка кинозала скрыта, но зрителю полоса
      // прогресса нужна: других контролов плеера у него нет.
      ui.cinemaPanel.classList.toggle("is-viewer", locked || guestViewer);
    }
    if (ui.cinemaUrlInput) {
      ui.cinemaUrlInput.disabled = locked || guestViewer;
    }
    if (ui.cinemaLoadBtn) {
      ui.cinemaLoadBtn.hidden = locked || guestViewer;
    }
    if (ui.cinemaFileBtn) {
      // Файл с диска выбирается только на компьютере хоста: гостю сервер
      // файл не прочитает, а на телефоне кинозал работает по ссылке.
      ui.cinemaFileBtn.hidden = locked || guestViewer || !canPickFile;
      ui.cinemaFileBtn.disabled = !canPickFile;
    }
    if (ui.cinemaFileInput) {
      ui.cinemaFileInput.disabled = !canPickFile;
    }
    if (ui.cinemaCatalogBtn) {
      // Каталог — тоже управление просмотром: у зрителя и гостя он скрыт.
      ui.cinemaCatalogBtn.hidden = locked || guestViewer;
    }
    cinemaCatalogSync();
    if (ui.cinemaVolumeWrap) {
      ui.cinemaVolumeWrap.hidden = !state.cinemaSource.url;
    }
    // Кнопка «Включить звук» нужна только пока автозапуск был заглушён.
    syncCinemaSoundUi();
    // «Мини-окно» показываем на ПК, когда фильм уже загружен.
    syncCinemaPipUi();
    // Кнопка разворота видео в плеере — у зрителя без нативных контролов.
    syncCinemaExpandUi();
    if (ui.cinemaStopBtn) {
      // Кнопка «Завершить просмотр» нужна, когда фильм уже включён.
      const solo = Boolean(state.cinemaSolo);
      ui.cinemaStopBtn.hidden = !state.cinemaSource.url || guestViewer;
      ui.cinemaStopBtn.title = solo
        ? "Закрыть фильм"
        : cinemaIsLeader()
          ? "Остановить фильм у всех участников комнаты"
          : "Выйти из просмотра (фильм останется у остальных)";
      const label = ui.cinemaStopBtn.querySelector("span");
      if (label) {
        label.textContent = solo
          ? "Завершить просмотр"
          : cinemaIsLeader()
            ? "Завершить для всех"
            : "Выйти из просмотра";
      }
    }
    // Звук переключает ведущий: у зрителя список дорожек только для чтения.
    renderCinemaTracks();
    // Роль могла смениться (вход в комнату, конец фильма): полоса прогресса
    // у зрителя появляется и пропадает вместе с ней.
    updateCinemaSeekUi();
    cinemaSeekTickerSync();
  }

  // Все участники играют один и тот же поток через сервер комнаты:
  // так работают подписанные CDN-ссылки и CORS у HLS-сегментов.
  function cinemaStreamUrl(source) {
    const url = String((source && source.url) || "");
    if (!url) {
      return "";
    }
    // Фильм, который браузер не понимает (MKV/HEVC/AC-3), идёт через ffmpeg
    // сервера комнаты: это тот же файл, но уже MP4 (H.264 + AAC).
    if (source && source.transcode && source.fileId) {
      return cinemaTranscodeUrl(
        source,
        (state.cinemaTranscode && state.cinemaTranscode.offset) || 0,
        (state.cinemaTranscode && state.cinemaTranscode.sid) || ""
      );
    }
    if (cinemaIsInternetSource(source)) {
      // ctx — подпись заголовков конкретного фильма: у разных фильмов на одном
      // CDN разные Referer/Cookie, и общий заголовок хоста их затирает.
      const ctx = String((source && source.ctx) || "");
      const tail = ctx ? `&ctx=${encodeURIComponent(ctx)}` : "";
      return `/api/cinema/proxy?url=${encodeURIComponent(url)}${tail}`;
    }
    const fileId = String((source && source.fileId) || "");
    if (String((source && source.provider) || "") === "room" && fileId) {
      // Свой файл играем прямо со своего сервера: у ведущего не будет ни
      // петли NAT, ни прокси через самоподписанный сертификат.
      const localUrl = String((source && source.localUrl) || "");
      if (localUrl && isSameOriginUrl(localUrl)) {
        return localUrl;
      }
      // Фильм с компьютера участника: адрес раздатчика знает сервер комнаты.
      return cinemaPlayableUrl(fileUrl(fileId, "stream"));
    }
    // Совместимость со старыми сборками (до 3.2.1): они присылали localUrl.
    return cinemaPlayableUrl(roomUrl((source && source.localUrl) || url));
  }

  // ------------------- Перекодирование фильмов (ffmpeg) -------------------- //
  // Браузер не умеет MKV, AVI, HEVC и AC-3. Сервер комнаты читает файл с
  // диска и отдаёт fragmented MP4, но у такого потока нет собственного
  // таймлайна: позиция = смещение (offset) + currentTime, а перемотка — это
  // новый запрос к /api/cinema/stream с параметром start.
  let cinemaSeekTimer = 0;

  function cinemaNewSid() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID().replace(/-/g, "");
      }
    } catch (error) {
      /* старый WebView без crypto.randomUUID */
    }
    return `c${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
  }

  function cinemaTranscodeActive() {
    const info = state.cinemaTranscode;
    return Boolean(info && info.active);
  }

  // Нужен ли поток ffmpeg: MKV/HEVC/AC-3 браузер не играет сам, а выбранная
  // звуковая дорожка (не первая) в прямом проигрыше недоступна.
  function cinemaNeedsTranscode(source) {
    const info = source || {};
    if (!info.fileId) {
      return false;
    }
    return Boolean(info.transcode || Number(info.audio || 0) > 0);
  }

  function cinemaTranscodeUrl(source, time, sid) {
    const fileId = String((source && source.fileId) || "");
    const offset = Math.max(0, Number(time) || 0);
    const key = String(sid || "");
    const audio = Math.max(0, Number((source && source.audio) || 0) || 0);
    const path =
      `/api/cinema/stream?fileId=${encodeURIComponent(fileId)}` +
      `&start=${encodeURIComponent(offset.toFixed(1))}` +
      `&sid=${encodeURIComponent(key)}` +
      `&audio=${encodeURIComponent(String(audio))}`;
    // Адрес всегда от сервера комнаты: ffmpeg запускается там, где лежит файл.
    // У зрителя cinemaPlayableUrl обернёт чужой адрес в свой /api/media/proxy.
    return cinemaPlayableUrl(roomUrl(path));
  }

  // ------------------- Дорожки фильма: звук и субтитры --------------------- //
  // Звуковую дорожку ведущий выбирает для всех (ffmpeg перезапускается с
  // другой -map), субтитры каждый зритель включает себе сам: сервер отдаёт
  // WebVTT, браузер накладывает текст на видео.
  const CINEMA_LANG_NAMES = {
    rus: "Русский",
    ru: "Русский",
    eng: "English",
    en: "English",
    ukr: "Українська",
    uk: "Українська",
    ger: "Deutsch",
    deu: "Deutsch",
    de: "Deutsch",
    fra: "Français",
    fre: "Français",
    fr: "Français",
    spa: "Español",
    es: "Español",
    ita: "Italiano",
    it: "Italiano",
    jpn: "日本語",
    ja: "日本語",
    kor: "한국어",
    ko: "한국어",
    zho: "中文",
    chi: "中文",
    zh: "中文",
    pol: "Polski",
    pl: "Polski",
    tur: "Türkçe",
    tr: "Türkçe",
    und: "",
  };

  function cinemaLangLabel(code) {
    const key = String(code || "").trim().toLowerCase();
    if (!key) {
      return "";
    }
    if (Object.prototype.hasOwnProperty.call(CINEMA_LANG_NAMES, key)) {
      return CINEMA_LANG_NAMES[key];
    }
    return key.toUpperCase();
  }

  function cinemaTrackLabel(track, fallback) {
    const info = track || {};
    const title = String(info.title || "").trim();
    const lang = cinemaLangLabel(info.language);
    const parts = [];
    if (title) {
      parts.push(title);
    }
    if (lang && lang !== title) {
      parts.push(lang);
    }
    if (!parts.length) {
      const codec = String(info.codec || "").trim();
      parts.push(codec ? codec.toUpperCase() : String(fallback || ""));
    }
    return parts.join(" · ");
  }

  function cinemaSubtitlesUrl(source, index) {
    const fileId = String((source && source.fileId) || "");
    const track = Math.max(0, Number(index) || 0);
    const path =
      `/api/cinema/subtitles?fileId=${encodeURIComponent(fileId)}` +
      `&track=${encodeURIComponent(String(track))}`;
    // Субтитры отдаёт сервер комнаты (как и поток), зритель берёт их через
    // свой прокси — так же, как поток перекодирования.
    return cinemaPlayableUrl(roomUrl(path));
  }

  function cinemaTracksList(name) {
    const source = state.cinemaSource || {};
    const list = source[name];
    return Array.isArray(list) ? list : [];
  }

  // Показывает селекторы звука и субтитров, когда у фильма есть из чего выбрать.
  function renderCinemaTracks() {
    const box = ui.cinemaTracks;
    const audioTracks = cinemaTracksList("audioTracks");
    const subtitleTracks = cinemaTracksList("subtitleTracks");
    const hasSource = Boolean(state.cinemaSource && state.cinemaSource.url);
    const canAudio = hasSource && audioTracks.length > 0;
    const canSubtitles =
      hasSource && subtitleTracks.some((track) => track && track.supported !== false);
    if (ui.cinemaAudioWrap) {
      ui.cinemaAudioWrap.hidden = !canAudio;
    }
    if (ui.cinemaSubtitlesWrap) {
      ui.cinemaSubtitlesWrap.hidden = !canSubtitles;
    }
    if (box) {
      box.hidden = !(canAudio || canSubtitles);
    }
    const audioSelect = ui.cinemaAudioSelect;
    if (audioSelect) {
      const current = Math.max(0, Number(state.cinemaSource.audio) || 0);
      audioSelect.textContent = "";
      audioTracks.forEach((track, index) => {
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = cinemaTrackLabel(track, `№${index + 1}`);
        audioSelect.appendChild(option);
      });
      const lastIndex = Math.max(0, audioTracks.length - 1);
      audioSelect.value = String(Math.min(current, lastIndex));
      // Звук переключает ведущий: у зрителя список только для информации.
      const leader = cinemaIsLeader() || Boolean(state.cinemaSolo);
      audioSelect.disabled = !leader;
      audioSelect.title = leader ? "" : t("Звук переключает ведущий");
    }
    const subtitleSelect = ui.cinemaSubtitlesSelect;
    if (subtitleSelect) {
      const current = Number(state.cinemaSubtitles);
      subtitleSelect.textContent = "";
      const off = document.createElement("option");
      off.value = "-1";
      off.textContent = t("Выкл.");
      subtitleSelect.appendChild(off);
      subtitleTracks.forEach((track, index) => {
        if (!track || track.supported === false) {
          return;
        }
        const option = document.createElement("option");
        option.value = String(index);
        option.textContent = cinemaTrackLabel(track, `№${index + 1}`);
        subtitleSelect.appendChild(option);
      });
      subtitleSelect.value = String(
        current >= 0 && subtitleTracks[current] ? current : -1
      );
    }
  }

  // Прикрепляет выбранные зрителем субтитры к <video> (WebVTT с сервера).
  function applyCinemaSubtitles(value) {
    const video = ui.cinemaVideo;
    const source = state.cinemaSource || {};
    const tracks = cinemaTracksList("subtitleTracks");
    const index = Number(value);
    const valid =
      Number.isFinite(index) &&
      index >= 0 &&
      tracks[index] &&
      tracks[index].supported !== false &&
      source.fileId
        ? index
        : -1;
    state.cinemaSubtitles = valid;
    if (!video) {
      return valid;
    }
    Array.from(video.querySelectorAll("track[data-cinema]")).forEach((node) => {
      node.remove();
    });
    if (valid < 0) {
      return valid;
    }
    const element = document.createElement("track");
    element.kind = "subtitles";
    element.label = cinemaTrackLabel(tracks[valid], `№${valid + 1}`);
    element.srclang = String(tracks[valid].language || "und");
    element.src = cinemaSubtitlesUrl(source, valid);
    element.default = true;
    element.dataset.cinema = String(valid);
    video.appendChild(element);
    try {
      if (element.track) {
        element.track.mode = "showing";
      }
    } catch (error) {
      /* браузер сам включит дорожку после загрузки WebVTT */
    }
    return valid;
  }

  function cinemaSelectSubtitles(value) {
    const track = applyCinemaSubtitles(value);
    renderCinemaTracks();
    flashCinema(track >= 0 ? t("Субтитры включены") : t("Субтитры выключены"));
    return track;
  }

  // Переключение звуковой дорожки: ведущий выбирает для всех участников.
  function cinemaSelectAudio(value) {
    const source = state.cinemaSource || {};
    const tracks = cinemaTracksList("audioTracks");
    if (!source.url || !source.fileId || !tracks.length) {
      return false;
    }
    if (!cinemaIsLeader() && !state.cinemaSolo) {
      flashCinema(t("Звук переключает ведущий"));
      renderCinemaTracks();
      return false;
    }
    const next = Math.max(0, Math.min(Number(value) || 0, tracks.length - 1));
    const previous = Math.max(0, Number(source.audio) || 0);
    if (next === previous) {
      renderCinemaTracks();
      return true;
    }
    source.audio = next;
    const video = ui.cinemaVideo;
    const time = cinemaGlobalTime();
    const playing =
      Boolean(video && !video.paused) ||
      Boolean(state.cinemaClock && state.cinemaClock.playing);
    if (cinemaNeedsTranscode(source)) {
      // Поток ffmpeg перезапускается с другой дорожкой: звук начинается с
      // той же секунды, чтобы зрители не отстали от ведущего.
      restartCinemaTranscode(time, playing);
    } else {
      // Файл шёл напрямую — возвращаемся к прямому источнику без ffmpeg.
      applyCinemaSource(source, { time, autoplay: playing });
    }
    renderCinemaTracks();
    flashCinema(`🔊 ${cinemaTrackLabel(tracks[next], "№" + (next + 1))}`);
    if (state.inCall && cinemaIsLeader()) {
      // Остальным участникам: та же дорожка и то же место фильма.
      sendCinemaMessage({
        type: "cinema_sync",
        action: "audio",
        audio: next,
        time,
        paused: !playing,
      });
    }
    return true;
  }

  // Общее время фильма: транскод начинается с нуля, а реальная позиция
  // считается от смещения, с которого запущен ffmpeg.
  function cinemaGlobalTime() {
    const video = ui.cinemaVideo;
    const local = Math.max(0, Number(video && video.currentTime) || 0);
    const info = state.cinemaTranscode;
    return info && info.active ? Math.max(0, info.offset + local) : local;
  }

  function cinemaSeekTickerStop() {
    if (cinemaSeekTimer) {
      window.clearInterval(cinemaSeekTimer);
      cinemaSeekTimer = 0;
    }
  }

  // Часы полосы прогресса идут, пока открыт кинозал с фильмом: у ведущего —
  // ради перемотки транскода, у зрителя — чтобы полоса двигалась.
  function cinemaSeekTickerSync() {
    const hasSource = Boolean(state.cinemaSource && state.cinemaSource.url);
    const need = Boolean(
      state.cinemaOpen &&
        hasSource &&
        (cinemaTranscodeActive() || cinemaViewerMode())
    );
    if (!need) {
      cinemaSeekTickerStop();
      return;
    }
    if (!cinemaSeekTimer) {
      cinemaSeekTimer = window.setInterval(updateCinemaSeekUi, 500);
    }
  }

  // Длительность фильма для полосы прогресса: у транскода её знает сервер
  // (ffprobe), у интернет-потока и файла — источник или сам проигрыватель.
  function cinemaProgressTotal() {
    const info = state.cinemaTranscode;
    if (info && info.active) {
      const known = Math.max(0, Number(info.duration) || 0);
      if (known > 0) {
        return known;
      }
    }
    const source = Math.max(
      0,
      Number(state.cinemaSource && state.cinemaSource.duration) || 0
    );
    if (source > 0) {
      return source;
    }
    const video = ui.cinemaVideo;
    const raw = Number(video && video.duration);
    return Number.isFinite(raw) && raw > 0 ? raw : 0;
  }

  // Полоса прогресса внизу кинозала. Ведущему она нужна только для перемотки
  // транскода (у него есть родные контролы плеера), а зрителю — как индикатор:
  // своих кнопок плеера у него нет, ползунок ему выключен (disabled).
  function updateCinemaSeekUi() {
    const hasSource = Boolean(state.cinemaSource && state.cinemaSource.url);
    const active = Boolean(cinemaTranscodeActive() && hasSource);
    const total = cinemaProgressTotal();
    const viewer = cinemaViewerMode();
    const show = hasSource && (active || (viewer && total > 0));
    if (ui.cinemaSeekWrap) {
      ui.cinemaSeekWrap.hidden = !show;
    }
    if (ui.cinemaVideo) {
      ui.cinemaVideo.classList.toggle("is-transcode", active);
    }
    if (!show) {
      return;
    }
    const position = cinemaGlobalTime();
    if (ui.cinemaSeek) {
      const max = Math.max(1, Math.round(total || position + 1));
      ui.cinemaSeek.max = String(max);
      // Пока зритель тянет ползунок, значение не перебиваем часами.
      if (!ui.cinemaSeek.matches(":active")) {
        ui.cinemaSeek.value = String(Math.round(Math.min(position, max)));
      }
    }
    if (ui.cinemaTime) {
      ui.cinemaTime.textContent =
        total > 0
          ? `${cinemaTime(position)} / ${cinemaTime(total)}`
          : cinemaTime(position);
    }
  }

  // Останавливает ffmpeg этого зрителя: процесс не должен читать диск после
  // выхода из кинозала, смены фильма или закрытия окна.
  function stopCinemaTranscode(keepalive) {
    const info = state.cinemaTranscode;
    const sid = String((info && info.sid) || "");
    // Гасим ffmpeg только на своём сервере: у зрителя поток перекодирует
    // компьютер хоста, и его процесс останавливать отсюда нельзя.
    if (sid && cinemaStreamOwnServer()) {
      try {
        fetch("/api/cinema/stream/stop", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ sid }),
          keepalive: Boolean(keepalive),
        }).catch(() => null);
      } catch (error) {
        /* страница уже закрывается */
      }
    }
    state.cinemaTranscode = { active: false, sid: "", offset: 0, duration: 0 };
    cinemaSeekTickerStop();
    updateCinemaSeekUi();
  }

  // Запускает (или перезапускает) поток с нужной секунды. Сервер гасит
  // прежний процесс этого sid перед стартом нового: лишних ffmpeg нет.
  function startCinemaTranscode(source, time, options) {
    const video = ui.cinemaVideo;
    if (!video || !source || !source.fileId) {
      return false;
    }
    const opts = options || {};
    const info = state.cinemaTranscode || {};
    const sid = String(opts.sid || info.sid || "") || cinemaNewSid();
    const offset = Math.max(0, Number(time) || 0);
    state.cinemaTranscode = {
      active: true,
      sid,
      offset,
      duration: Math.max(0, Number(source.duration || info.duration) || 0),
    };
    cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
    video.classList.add("is-transcode");
    video.src = cinemaTranscodeUrl(source, offset, sid);
    video.load();
    // video.load() пересобирает дорожки: выбранные зрителем субтитры
    // возвращаем на место, иначе после перемотки они бы пропали.
    if (Number(state.cinemaSubtitles) >= 0) {
      applyCinemaSubtitles(state.cinemaSubtitles);
    }
    if (opts.autoplay) {
      seekWhenReady(video, 0, () => tryPlayRemote(video));
    }
    updateCinemaSeekUi();
    cinemaSeekTickerSync();
    return true;
  }

  function restartCinemaTranscode(time, playing) {
    const source = state.cinemaSource || {};
    if (!cinemaNeedsTranscode(source)) {
      return false;
    }
    const video = ui.cinemaVideo;
    const shouldPlay =
      typeof playing === "boolean"
        ? playing
        : Boolean(
            (video && !video.paused) ||
              (state.cinemaClock && state.cinemaClock.playing)
          );
    return startCinemaTranscode(source, time, {
      autoplay: shouldPlay,
      sid: state.cinemaTranscode && state.cinemaTranscode.sid,
    });
  }

  // Перемотка: обычному файлу хватает currentTime, потоку ffmpeg нужен
  // новый запрос с другой секундой.
  function seekCinemaTo(time) {
    const video = ui.cinemaVideo;
    const target = Math.max(0, Number(time) || 0);
    if (!video) {
      return;
    }
    if (!cinemaTranscodeActive()) {
      try {
        video.currentTime = target;
      } catch (error) {
        /* метаданные ещё не готовы */
      }
      return;
    }
    restartCinemaTranscode(
      target,
      Boolean(state.cinemaClock && state.cinemaClock.playing)
    );
  }

  // ------------------- Управление просмотром с клавиатуры ------------------- //
  // Горячие клавиши и кнопки MediaSession работают одинаково: ведущий меняет
  // паузу и время у всех, зритель получает подсказку «управляет ведущий».
  function cinemaControlReady() {
    return Boolean(
      cinemaAvailable() &&
        state.cinemaOpen &&
        state.cinemaSource &&
        state.cinemaSource.url &&
        ui.cinemaVideo
    );
  }

  function cinemaTogglePlay() {
    const video = ui.cinemaVideo;
    if (!cinemaControlReady() || !video) {
      return false;
    }
    if (cinemaIsLockedViewer()) {
      flashCinema(`Паузой управляет ${state.cinemaLeaderName || "ведущий"}`);
      return false;
    }
    if (video.paused) {
      if (state.cinemaSoundBlocked) {
        cinemaEnableSound();
      } else {
        tryPlayRemote(video);
      }
      flashCinema("▶ Просмотр");
    } else {
      video.pause();
      flashCinema("⏸ Пауза");
    }
    return true;
  }

  function cinemaNudge(delta) {
    const video = ui.cinemaVideo;
    const step = Number(delta) || 0;
    if (!cinemaControlReady() || !video || !step) {
      return false;
    }
    if (cinemaIsLockedViewer()) {
      flashCinema(`Перематывает ${state.cinemaLeaderName || "ведущий"}`);
      return false;
    }
    const total = Math.max(0, Number(state.cinemaTranscode.duration) || 0);
    const wanted = Math.max(0, cinemaGlobalTime() + step);
    const target = total > 0 ? Math.min(wanted, Math.max(0, total - 0.5)) : wanted;
    if (cinemaTranscodeActive()) {
      // Сначала общие часы, потом перезапуск потока: иначе сверка вернёт
      // плеер на прежнюю секунду.
      cinemaSetClock(target, !video.paused);
      restartCinemaTranscode(target, !video.paused);
      state.cinemaApplyUntil = 0;
      broadcastCinemaAction("seek");
    } else {
      seekCinemaTo(target);
      cinemaSetClock(target, !video.paused);
    }
    const sign = step > 0 ? "+" : "−";
    flashCinema(`⏩ ${sign}${Math.abs(step)} с · ${cinemaTime(target)}`);
    return true;
  }

  function cinemaVolumeNudge(delta) {
    const video = ui.cinemaVideo;
    const step = Number(delta) || 0;
    if (!cinemaControlReady() || !video) {
      return false;
    }
    const next = Math.max(
      0,
      Math.min(1, Math.round((Number(state.cinemaVolume) + step) * 100) / 100)
    );
    state.cinemaVolume = next;
    video.muted = next === 0;
    cinemaApplyVolume();
    if (ui.cinemaVolume) {
      ui.cinemaVolume.value = String(next);
    }
    if (state.cinemaSoundBlocked && next > 0) {
      state.cinemaSoundBlocked = false;
      syncCinemaSoundUi();
    }
    try {
      window.localStorage.setItem("garnyds.cinema.volume", String(next));
    } catch (error) {
      /* приватный режим браузера может запрещать localStorage */
    }
    flashCinema(
      next === 0 ? "🔇 Звук выключен" : `🔊 Громкость ${Math.round(next * 100)}%`
    );
    return true;
  }

  // Клавиша M при открытом кинозале глушит фильм, а не микрофон звонка.
  // Желаемая громкость при этом сохраняется: включаем звук обратно той же.
  function cinemaToggleMute() {
    const video = ui.cinemaVideo;
    if (!cinemaControlReady() || !video) {
      return false;
    }
    if (video.muted) {
      if (state.cinemaSoundBlocked) {
        return cinemaEnableSound();
      }
      video.muted = false;
      if (!(Number(state.cinemaVolume) > 0)) {
        state.cinemaVolume = 0.7;
        if (ui.cinemaVolume) {
          ui.cinemaVolume.value = "0.7";
        }
      }
      cinemaApplyVolume();
      flashCinema(`🔊 Звук включён · ${Math.round(state.cinemaVolume * 100)}%`);
    } else {
      video.muted = true;
      flashCinema("🔇 Звук выключен");
    }
    return true;
  }

  // Узнаёт у сервера, можно ли играть файл напрямую или нужен ffmpeg.
  async function probeCinemaMedia(fileId) {
    const id = String(fileId || "");
    if (!id) {
      return null;
    }
    try {
      const response = await fetch(
        `/api/cinema/info?fileId=${encodeURIComponent(id)}`
      );
      if (!response.ok) {
        return null;
      }
      return await response.json().catch(() => null);
    } catch (error) {
      return null;
    }
  }

  // Ссылка на страницу превращается в прямой поток на сервере (yt-dlp).
  async function resolveCinemaStream(source) {
    if (!source || !source.url) {
      return null;
    }
    // Каталог уже отдал прямой поток: разбирать страницу площадки не нужно.
    if (source.resolved) {
      return source;
    }
    if (!cinemaIsInternetSource(source)) {
      return source;
    }
    setCinemaStatus("Готовлю поток по ссылке…");
    let payload = null;
    try {
      const response = await fetch("/api/cinema/resolve", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: source.link || source.url }),
      });
      payload = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
    } catch (error) {
      setCinemaStatus("");
      showToast(
        `Не удалось открыть ссылку: ${(error && error.message) || "ошибка"}`
      );
      return null;
    }
    if (!payload || !payload.url) {
      setCinemaStatus("");
      showToast("Площадка не отдала прямой поток видео");
      return null;
    }
    return {
      kind: payload.kind || "video",
      provider: "internet",
      url: String(payload.url),
      link: source.link || source.url,
      ctx: String(payload.ctx || ""),
      title: payload.title || source.title || "Видео по ссылке",
      // Длительность из yt-dlp: по ней зритель видит полосу прогресса, пока
      // сам поток ещё не отдал метаданные.
      duration: Math.max(0, Number(payload.duration) || 0),
    };
  }

  // Ждём готовности медиа вместо фиксированной паузы: HLS отдаёт метаданные
  // позже 700 мс, из-за чего зритель раньше начинал фильм с нуля.
  function seekWhenReady(video, time, onReady) {
    const target = Math.max(0, Number(time) || 0);
    let done = false;
    const finish = () => {
      if (done) {
        return;
      }
      done = true;
      window.clearTimeout(timer);
      video.removeEventListener("loadedmetadata", finish);
      video.removeEventListener("canplay", finish);
      if (target > 0) {
        try {
          video.currentTime = target;
        } catch (error) {
          /* метаданные ещё не готовы */
        }
      }
      if (typeof onReady === "function") {
        onReady();
      }
    };
    const timer = window.setTimeout(finish, CINEMA_SEEK_TIMEOUT);
    video.addEventListener("loadedmetadata", finish);
    video.addEventListener("canplay", finish);
    if (video.readyState >= 1) {
      window.setTimeout(finish, 0);
    }
  }

  function clearCinemaSource(options) {
    const opts = options || {};
    // Место просмотра сохраняем до сброса источника: «Продолжить» вернёт туда.
    cinemaWatchProgressStore(false);
    // Фильм закрывается — приглушение под голос снимаем.
    cinemaDuckReset();
    // Фильм закрыт — плавающее окно мини-плеера тоже должно исчезнуть.
    closeCinemaPip();
    destroyCinemaHls();
    // Фильм закрыт: ffmpeg зрителя больше не нужен (процесс читал файл).
    stopCinemaTranscode(false);
    stopCinemaBufferWatch();
    cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
    const video = ui.cinemaVideo;
    if (video) {
      try {
        video.pause();
      } catch (error) {
        /* видео ещё не загружено */
      }
      video.removeAttribute("src");
      video.srcObject = null;
      try {
        video.load();
      } catch (error) {
        /* пустой источник */
      }
      Array.from(video.querySelectorAll("track[data-cinema]")).forEach((node) => {
        node.remove();
      });
      video.hidden = true;
      video.playbackRate = 1;
      video.muted = false;
      cinemaApplyVolume();
    }
    state.cinemaSoundBlocked = false;
    syncCinemaSoundUi();
    syncCinemaExpandUi();
    if (ui.cinemaEmpty) {
      ui.cinemaEmpty.hidden = false;
    }
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = true;
    }
    state.cinemaSource = {
      kind: "",
      provider: "",
      fileId: "",
      url: "",
      link: "",
      ctx: "",
      title: "",
      transcode: false,
      duration: 0,
      audio: 0,
      audioTracks: [],
      subtitleTracks: [],
    };
    // Субтитры и выбранный звук закрытого фильма к новому не относятся.
    state.cinemaSubtitles = -1;
    // Фильм закрыт — свёрнутого кинозала больше нет.
    state.cinemaMini = false;
    state.cinemaClock = null;
    state.cinemaWaiting = false;
    state.cinemaLeaderId = null;
    state.cinemaLeaderName = "";
    // Фильм каталога закрыт — селекторы озвучки/серии над плеером убираем.
    state.cinemaCurrent = null;
    cinemaVariantsRender();
    renderCinemaTracks();
    updateCinemaRoleUi();
    updateCinemaNow();
    syncMediaSession();
    if (!opts.silent) {
      setCinemaStatus("Источник не выбран. Вставьте ссылку или выберите файл с ПК.");
    }
  }

  // Источник применяется и у ведущего, и у зрителей: играет один и тот же поток.
  function applyCinemaSource(source, options) {
    const opts = options || {};
    const video = ui.cinemaVideo;
    if (!video || !source || !source.url) {
      return false;
    }
    destroyCinemaHls();
    // Новый фильм: прежний ffmpeg этого зрителя останавливаем, иначе он
    // продолжит читать старый файл.
    stopCinemaTranscode(false);
    cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
    try {
      video.pause();
    } catch (error) {
      /* видео ещё не загружено */
    }
    video.removeAttribute("src");
    video.srcObject = null;
    try {
      video.load();
    } catch (error) {
      /* пустой источник */
    }
    if (ui.cinemaEmpty) {
      ui.cinemaEmpty.hidden = true;
    }
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = true;
    }
    state.cinemaWaiting = false;
    state.cinemaSource = {
      kind: source.kind || "video",
      provider: source.provider || "",
      fileId: source.fileId || "",
      url: source.url,
      link: source.link || (source.provider === "room" ? "" : source.url),
      localUrl: source.localUrl || "",
      ctx: String(source.ctx || ""),
      title: source.title || "Видео",
      transcode: Boolean(source.transcode),
      duration: Math.max(0, Number(source.duration) || 0),
      // Звук выбирает ведущий (он же рассылает выбор всем), списки дорожек
      // приходят с сервера или от ведущего в cinema_load.
      audio: Math.max(0, Number(source.audio) || 0),
      audioTracks: Array.isArray(source.audioTracks) ? source.audioTracks.slice() : [],
      subtitleTracks: Array.isArray(source.subtitleTracks)
        ? source.subtitleTracks.slice()
        : [],
    };
    // Выбор субтитров у зрителя свой: к фильму без субтитров он сбрасывается.
    if (!state.cinemaSource.subtitleTracks.length) {
      state.cinemaSubtitles = -1;
    }
    updateCinemaNow();
    updateCinemaRoleUi();
    renderCinemaTracks();
    syncMediaSession();
    if (ui.cinemaUrlInput) {
      ui.cinemaUrlInput.value = state.cinemaSource.link;
      // Фокус уходит с поля ссылки: иначе пробел печатал бы пробел в строке,
      // а не ставил фильм на паузу.
      if (document.activeElement === ui.cinemaUrlInput) {
        ui.cinemaUrlInput.blur();
      }
    }
    video.hidden = false;
    video.playbackRate = 1;
    video.muted = false;
    // Громкость зрителя применяем к каждому новому источнику и не теряем её,
    // если автозапуск был заглушён браузером.
    cinemaApplyVolume();
    state.cinemaSoundBlocked = false;
    syncCinemaSoundUi();
    const url = cinemaStreamUrl(state.cinemaSource);
    const startAt = Math.max(0, Number(opts.time) || 0);
    const start = () => {
      if (opts.autoplay) {
        tryPlayRemote(video);
      }
    };
    // MKV/HEVC/AC-3 браузер не играет: поток готовит ffmpeg сервера, и
    // перемотка у него своя (seekCinemaTo), а не currentTime. Выбранная
    // звуковая дорожка (не первая) тоже требует потока.
    if (cinemaNeedsTranscode(state.cinemaSource)) {
      const started = startCinemaTranscode(state.cinemaSource, startAt, {
        autoplay: Boolean(opts.autoplay),
      });
      startCinemaBufferWatch();
      return started;
    }
    if (state.cinemaSource.kind === "hls") {
      let HlsClass = window.Hls;
      if (!HlsClass) {
        // Первый HLS-поток: подгружаем hls.js и повторяем применение источника.
        setCinemaStatus("Загружаю HLS-плеер…");
        ensureHlsLibrary()
          .then(() => {
            if (
              state.cinemaSource.kind === "hls" &&
              state.cinemaSource.url === source.url &&
              ui.cinemaVideo &&
              !ui.cinemaVideo.src
            ) {
              applyCinemaSource(source, opts);
            }
          })
          .catch((error) => {
            setCinemaStatus(
              "HLS-плеер не загрузился: " +
                String((error && error.message) || error || "ошибка")
            );
            clientLog("hls.js: " + String((error && error.message) || error || ""));
          });
        return true;
      }
      HlsClass = window.Hls;
      if (typeof HlsClass.isSupported === "function" && HlsClass.isSupported()) {
        const hls = new HlsClass({ enableWorker: true, lowLatencyMode: false });
        state.cinemaHls = hls;
        setCinemaStatus("Загружаю HLS-поток…");
        hls.on(HlsClass.Events.MANIFEST_PARSED, () => {
          seekWhenReady(video, startAt, start);
        });
        hls.on(HlsClass.Events.ERROR, (event, data) => {
          if (!data || !data.fatal) {
            return;
          }
          destroyCinemaHls();
          setCinemaStatus(
            "HLS-поток не открылся: проверьте ссылку и доступность канала."
          );
        });
        hls.loadSource(url);
        hls.attachMedia(video);
        startCinemaBufferWatch();
        return true;
      }
    }
    video.src = url;
    video.load();
    // Прямой проигрыш тоже уважает выбранные зрителем субтитры.
    if (Number(state.cinemaSubtitles) >= 0) {
      applyCinemaSubtitles(state.cinemaSubtitles);
    }
    seekWhenReady(video, startAt, start);
    startCinemaBufferWatch();
    return true;
  }

  // Звук фильма. Chromium (и WebView2 внутри приложения) разрешает play() со
  // звуком только сразу после действия пользователя. Если фильм включил
  // ведущий, зритель в этот момент ничего не нажимал — поток стартует
  // беззвучно. Кнопка «Включить звук» даёт нужное действие, а громкость
  // зрителя при этом остаётся прежней (раньше она обнулялась).
  function syncCinemaSoundUi() {
    const button = ui.cinemaSoundBtn;
    if (!button) {
      return;
    }
    const show = Boolean(state.cinemaSoundBlocked && state.cinemaSource.url);
    button.hidden = !show;
    button.setAttribute("aria-hidden", show ? "false" : "true");
  }

  // Кнопка разворота самого видео в плеере: у зрителя без нативных контролов
  // (гость из браузера, зритель чужого потока) иначе развернуть фильм нечем.
  function syncCinemaExpandUi() {
    const button = ui.cinemaVideoExpand;
    if (!button) {
      return;
    }
    const viewer = cinemaViewerMode();
    const show = Boolean(
      viewer &&
        state.cinemaSource.url &&
        !state.cinemaFullscreen &&
        !cinemaPipActive()
    );
    button.hidden = !show;
    button.setAttribute("aria-hidden", show ? "false" : "true");
  }

  function cinemaSoundLevel() {
    const level = Number(state.cinemaVolume);
    return Number.isFinite(level) && level > 0 ? Math.min(1, level) : 1;
  }

  // Громкость, которая реально должна стоять на <video>: желаемая громкость
  // зрителя, умноженная на приглушение под голос. state.cinemaVolume и
  // ползунок при этом не меняются — приглушение временное.
  function cinemaExpectedVolume() {
    const duck = Number(state.cinemaDuck.level);
    const factor = Number.isFinite(duck) ? Math.max(0, Math.min(1, duck)) : 1;
    return Math.max(0, Math.min(1, cinemaSoundLevel() * factor));
  }

  function cinemaApplyVolume() {
    const video = ui.cinemaVideo;
    if (!video) {
      return;
    }
    const next = cinemaExpectedVolume();
    if (Math.abs(Number(video.volume) - next) > 0.005) {
      video.volume = next;
    }
  }

  function markCinemaSoundBlocked() {
    state.cinemaSoundBlocked = true;
    if (ui.cinemaVolumeWrap) {
      ui.cinemaVolumeWrap.hidden = !state.cinemaSource.url;
    }
    syncCinemaSoundUi();
    setCinemaStatus("Звук выключен браузером — нажмите «Включить звук».");
    flashCinema("🔊 Нажмите «Включить звук», чтобы слышать фильм");
    clientLog("кинозал: автозапуск со звуком заблокирован (NotAllowedError)");
  }

  // Включаем звук внутри действия пользователя: в этот момент play() разрешён.
  function cinemaEnableSound() {
    const video = ui.cinemaVideo;
    if (!video) {
      return false;
    }
    video.muted = false;
    cinemaApplyVolume();
    // Желаемая громкость остаётся прежней: приглушение под голос её не меняет.
    state.cinemaVolume = cinemaSoundLevel();
    if (ui.cinemaVolume) {
      ui.cinemaVolume.value = String(state.cinemaVolume);
    }
    const attempt = video.play();
    if (attempt && typeof attempt.catch === "function") {
      attempt.catch(() => {});
    }
    state.cinemaSoundBlocked = false;
    syncCinemaSoundUi();
    setCinemaStatus("Звук включён.");
    flashCinema("🔊 Звук включён");
    return true;
  }

  // Первое действие в окне (клик, тап, клавиша) снимает запрет автозапуска:
  // WebView2 выдаёт разрешение на звук только на короткое время после него.
  function watchCinemaSoundGesture() {
    if (state.cinemaSoundWatch) {
      return;
    }
    state.cinemaSoundWatch = true;
    const unlock = () => {
      if (!state.cinemaSoundBlocked || !state.cinemaSource.url) {
        return;
      }
      cinemaEnableSound();
    };
    document.addEventListener("pointerdown", unlock, true);
    document.addEventListener("keydown", unlock, true);
  }

  // Автозапуск браузер часто запрещает: тогда включаем беззвучно и показываем
  // кнопку звука, вместо того чтобы показывать чёрный экран.
  function tryPlayRemote(video, options) {
    const opts = options || {};
    const attempt = video.play();
    if (!attempt || typeof attempt.then !== "function") {
      return;
    }
    attempt.then(
      () => {
        if (state.cinemaSoundBlocked) {
          state.cinemaSoundBlocked = false;
          syncCinemaSoundUi();
        }
        if (opts.onOk) {
          opts.onOk();
        }
      },
      (error) => {
        if (error && error.name === "NotAllowedError") {
          video.muted = true;
          const muted = video.play();
          if (muted && typeof muted.catch === "function") {
            muted.catch(() => {});
          }
          markCinemaSoundBlocked();
          return;
        }
        setCinemaStatus("Нажмите Play, чтобы присоединиться к просмотру.");
      }
    );
  }

  // Окно вернулось из фона (поверх него было другое приложение): фильм должен
  // идти дальше сам, без перезапуска трансляции. Chromium в фоне может
  // приостановить воспроизведение или оборвать поток — догоняем сами.
  function cinemaResumeAfterFocus() {
    const source = state.cinemaSource || {};
    if (!source.url || !cinemaFilmOn()) {
      return false;
    }
    const video = ui.cinemaVideo;
    if (!video) {
      return false;
    }
    const clock = state.cinemaClock;
    if (clock && !clock.playing) {
      // Фильм стоит на паузе по команде — возобновлять нечего.
      return false;
    }
    const expected = cinemaExpectedTime();
    if (state.cinemaTranscode && state.cinemaTranscode.active) {
      const dead =
        Boolean(video.error) ||
        video.networkState === 3 ||
        (video.readyState === 0 && !video.paused);
      if (dead && expected !== null) {
        restartCinemaTranscode(Math.max(0, expected), true);
        return true;
      }
      if (video.paused) {
        tryPlayRemote(video);
        return true;
      }
      return false;
    }
    if (state.cinemaHls) {
      // hls.js мог отложить загрузку сегментов в фоне.
      try {
        if (state.cinemaHls.stopped) {
          state.cinemaHls.startLoad();
        }
      } catch (error) {
        /* плеер уже пересоздан */
      }
      if (
        video.error &&
        typeof state.cinemaHls.recoverMediaError === "function"
      ) {
        state.cinemaHls.recoverMediaError();
        return true;
      }
    }
    if (video.paused) {
      tryPlayRemote(video);
      return true;
    }
    return false;
  }

  // Ведущий включает фильм: сервер разбирает ссылку, всем уходит один поток.
  async function loadCinemaSource(raw, options) {
    const opts = options || {};
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return false;
    }
    // Источник может прийти готовым объектом (файл с ПК): detectCinemaSource
    // понимает только ссылку и от объекта вернул бы null — фильм не включался.
    const base =
      opts.source || (raw && typeof raw === "object" ? raw : detectCinemaSource(raw));
    if (!base) {
      showToast("Нужна ссылка вида https://… или файл с ПК");
      return false;
    }
    const source = await resolveCinemaStream(base);
    if (!source) {
      return false;
    }
    const time = Math.max(0, Number(opts.time) || 0);
    const paused = Boolean(opts.paused);
    state.cinemaLeaderId = state.peerId || state.cinemaLeaderId;
    state.cinemaLeaderName = state.name;
    if (!state.cinemaOpen) {
      openCinema();
    }
    applyCinemaSource(source, { time, autoplay: !paused });
    cinemaSetClock(time, !paused);
    sendCinemaMessage({
      type: "cinema_load",
      source: {
        kind: source.kind,
        provider: source.provider,
        fileId: source.fileId || "",
        url: source.url,
        link: source.link,
        ctx: String(source.ctx || ""),
        title: source.title,
        transcode: Boolean(source.transcode),
        duration: Number(source.duration) || 0,
        audio: Math.max(0, Number(source.audio) || 0),
        audioTracks: Array.isArray(source.audioTracks) ? source.audioTracks : [],
        subtitleTracks: Array.isArray(source.subtitleTracks)
          ? source.subtitleTracks
          : [],
      },
      time,
      paused,
    });
    if (state.inCall) {
      startCinemaHeartbeat();
    }
    if (state.inCall) {
      setCinemaStatus(
        `Смотрят все: «${source.title}». Пауза и перемотка синхронны у участников.`
      );
      flashCinema(`[${state.name}] включил «${source.title}»`);
    } else {
      setCinemaStatus(
        `Вы смотрите: «${source.title}». Управление паузой и перемоткой — у вас.`
      );
      flashCinema(`▶ «${source.title}»`);
    }
    return true;
  }

  function onCinemaStop(message) {
    const author = cinemaAuthor(message);
    stopCinemaHeartbeat();
    clearCinemaSource({ silent: true });
    setCinemaStatus("Просмотр остановлен. Вставьте новую ссылку или выберите файл.");
    if (message && message.fromName) {
      flashCinema(`[${author}] остановил просмотр`);
    }
  }

  // Ведущий каждые 2 с присылает точное время: зрители не расходятся.
  function startCinemaHeartbeat() {
    stopCinemaHeartbeat();
    cinemaHeartbeatTimer = window.setInterval(() => {
      const video = ui.cinemaVideo;
      if (!state.inCall || !video || !state.cinemaSource.url || !cinemaIsLeader()) {
        return;
      }
      if (!cinemaFilmOn()) {
        return;
      }
      sendCinemaMessage({
        type: "cinema_sync",
        action: "heartbeat",
        time: cinemaGlobalTime(),
        paused: Boolean(video.paused),
      });
    }, CINEMA_HEARTBEAT_INTERVAL);
  }

  function stopCinemaHeartbeat() {
    if (cinemaHeartbeatTimer) {
      window.clearInterval(cinemaHeartbeatTimer);
      cinemaHeartbeatTimer = 0;
    }
  }

  // Управление доступно ведущему; попытка зрителя вернуть время вызывает сверку.
  function broadcastCinemaAction(action) {
    const video = ui.cinemaVideo;
    if (!cinemaAvailable() || !video || !state.cinemaSource.url) {
      return;
    }
    if (cinemaRemoteWindowOpen()) {
      return;
    }
    if (!cinemaIsLeader()) {
      const expected = cinemaExpectedTime();
      if (expected !== null && Math.abs(cinemaGlobalTime() - expected) > 0.4) {
        seekCinemaTo(expected);
        flashCinema("Управляет ведущий: пауза и перемотка синхронны у всех");
      }
      return;
    }
    const paused =
      action === "pause" ? true : action === "play" ? false : video.paused;
    const current = cinemaGlobalTime();
    if (state.cinemaSolo || !state.inCall) {
      // Автономный кинозал: часы нужны собственным паузам и перемотке,
      // рассылать команду некому и незачем.
      cinemaSetClock(current, !paused);
      return;
    }
    cinemaSetClock(current, !paused);
    sendCinemaMessage({
      type: "cinema_sync",
      action,
      time: current,
      paused,
    });
  }

  function onCinemaLoad(message) {
    const source = message && message.source;
    if (!source || !source.url) {
      return;
    }
    const time = Math.max(0, Number(message.time) || 0);
    const paused = Boolean(message.paused);
    const author = cinemaAuthor(message);
    const leaderId = (message && message.from) || null;
    if (leaderId) {
      state.cinemaLeaderId = leaderId;
    }
    state.cinemaLeaderName = author;
    cinemaSetClock(time, !paused);
    if (!cinemaFilmOn()) {
      state.cinemaPending = {
        type: "cinema_load",
        source,
        time,
        paused,
        fromName: author,
        from: leaderId,
      };
      showToast(
        `[${author}] включил «${source.title || "видео"}» — откройте «Кинозал», чтобы смотреть`
      );
      return;
    }
    applyCinemaSource(source, { time, autoplay: !paused });
    setCinemaStatus(
      `Смотрит [${author}]: «${source.title || "видео"}». Управляет ведущий.`
    );
    flashCinema(`[${author}] включил «${source.title || "видео"}»`);
  }

  function onCinemaSync(message) {
    if (!message) {
      return;
    }
    const action = String(message.action || "");
    if (
      action !== "play" &&
      action !== "pause" &&
      action !== "seek" &&
      action !== "heartbeat" &&
      action !== "audio"
    ) {
      return;
    }
    const from = (message && message.from) || "";
    if (from && state.peerId && from === state.peerId) {
      // Собственный отзвук: своё время уже применено локально.
      return;
    }
    if (from && state.cinemaLeaderId && from !== state.cinemaLeaderId) {
      // Слушаем только того, кто включил фильм.
      return;
    }
    const time = Math.max(0, Number(message.time) || 0);
    const paused =
      action === "pause" ? true : action === "play" ? false : Boolean(message.paused);
    cinemaSetClock(time, !paused);
    if (action === "audio") {
      // Ведущий сменил звуковую дорожку: у всех тот же дубляж и то же место.
      const tracks = cinemaTracksList("audioTracks");
      const next = Math.max(0, Number(message.audio) || 0);
      if (!tracks.length || next >= tracks.length) {
        return;
      }
      if (state.cinemaSource) {
        state.cinemaSource.audio = next;
      }
      if (state.cinemaPending && state.cinemaPending.source) {
        state.cinemaPending.source.audio = next;
      }
      if (!state.cinemaSource.url) {
        return;
      }
      if (!cinemaFilmOn() || cinemaRemoteWindowOpen()) {
        renderCinemaTracks();
        return;
      }
      renderCinemaTracks();
      flashCinema(
        `🔊 ${cinemaAuthor(message)}: ${cinemaTrackLabel(
          tracks[next],
          "№" + (next + 1)
        )}`
      );
      applyCinemaSource(state.cinemaSource, { time, autoplay: !paused });
      return;
    }
    if (!state.cinemaSource.url) {
      // Фильм ещё не открыт: держим ожидающий источник в актуальном состоянии.
      if (state.cinemaPending && state.cinemaPending.source) {
        state.cinemaPending.time = time;
        state.cinemaPending.paused = paused;
      }
      return;
    }
    if (!cinemaFilmOn() || cinemaRemoteWindowOpen()) {
      return;
    }
    const video = ui.cinemaVideo;
    if (!video) {
      return;
    }
    if (cinemaTranscodeActive()) {
      // У потока ffmpeg нет таймлайна: догоняем новой секундой запуска.
      // Малый разбег (окно вернулось из фона) не повод перезапускать поток.
      if (Math.abs(cinemaGlobalTime() - time) > CINEMA_TRANSCODE_RESYNC) {
        restartCinemaTranscode(time, !paused);
      } else if (paused) {
        if (!video.paused) {
          try {
            video.pause();
          } catch (error) {
            /* видео ещё не загружено */
          }
        }
      } else if (video.paused) {
        tryPlayRemote(video);
      }
    } else if (video.readyState < 1) {
      seekWhenReady(video, time, () => {
        if (!paused) {
          tryPlayRemote(video);
        }
      });
    } else {
      if (Math.abs((video.currentTime || 0) - time) > 0.4) {
        try {
          video.currentTime = time;
        } catch (error) {
          /* метаданные ещё не готовы */
        }
      }
      if (paused) {
        if (!video.paused) {
          try {
            video.pause();
          } catch (error) {
            /* видео ещё не загружено */
          }
        }
      } else if (video.paused) {
        tryPlayRemote(video);
      }
    }
    if (action !== "heartbeat") {
      flashCinema(describeCinemaAction(message));
    }
  }

  // Ведущий завершает просмотр для всех, зритель просто выходит локально.
  async function finishCinemaViewing() {
    if (!state.cinemaSource.url) {
      setCinemaStatus("Просмотр ещё не начат.");
      return false;
    }
    if (state.cinemaSolo) {
      // Автономный кинозал: закрываем фильм только у себя, комнаты нет.
      stopCinemaHeartbeat();
      clearCinemaSource({ silent: true });
      setCinemaStatus("Просмотр завершён. Вставьте новую ссылку или выберите файл.");
      flashCinema("Вы завершили просмотр");
      return true;
    }
    if (cinemaIsLeader()) {
      stopCinemaHeartbeat();
      sendCinemaMessage({ type: "cinema_stop" });
      clearCinemaSource({ silent: true });
      setCinemaStatus("Просмотр завершён. Вставьте новую ссылку или выберите файл.");
      flashCinema("Вы завершили просмотр для всех участников");
      return true;
    }
    clearCinemaSource({ silent: true });
    setCinemaStatus("Вы вышли из просмотра. Кинозал вернулся в исходное состояние.");
    flashCinema("Вы вышли из просмотра");
    return true;
  }

  // Догоняем общие часы: рывок при большом расхождении, плавно при малом.
  function cinemaResyncToClock(limit) {
    const video = ui.cinemaVideo;
    const clock = state.cinemaClock;
    const expected = cinemaExpectedTime();
    if (!video || !clock || expected === null || video.readyState < 2) {
      return;
    }
    const drift = cinemaGlobalTime() - expected;
    if (Math.abs(drift) > Math.max(limit, 3)) {
      seekCinemaTo(Math.max(0, expected));
      video.playbackRate = 1;
    } else if (Math.abs(drift) > limit) {
      video.playbackRate = drift < 0 ? 1.08 : 0.94;
      window.setTimeout(() => {
        if (ui.cinemaVideo) {
          ui.cinemaVideo.playbackRate = 1;
        }
      }, 4000);
    }
    if (clock.playing && video.paused) {
      tryPlayRemote(video);
    } else if (!clock.playing && !video.paused) {
      try {
        video.pause();
      } catch (error) {
        /* видео ещё не загружено */
      }
    }
  }

  function cinemaDriftTick() {
    if (!cinemaFilmOn() || !state.cinemaClock) {
      return;
    }
    if (state.cinemaSolo) {
      // Автономный кинозал: единственный зритель сам себе ведущий, сверять
      // время не с кем — иначе пауза и перемотка откатывались бы назад.
      return;
    }
    if (state.cinemaWaiting || cinemaRemoteWindowOpen()) {
      return;
    }
    if (cinemaIsInternetSource(state.cinemaSource)) {
      if (cinemaIsLeader()) {
        // Время ведущего — эталон, догонять некого.
        return;
      }
      cinemaResyncToClock(CINEMA_INTERNET_DRIFT_LIMIT);
      return;
    }
    cinemaResyncToClock(CINEMA_DRIFT_LIMIT);
  }

  // Автономный кинозал: фильм для себя, без комнаты и без рассылки участникам.
  function startCinemaSolo() {
    if (state.inCall) {
      return;
    }
    state.cinemaSolo = true;
    if (document.body) {
      document.body.classList.add("is-cinema-solo");
    }
    showScreen("cinema");
    openCinema();
  }

  // Выход из автономного режима (при переходе в комнату или после закрытия).
  function exitCinemaSolo() {
    if (!state.cinemaSolo) {
      return;
    }
    state.cinemaSolo = false;
    if (document.body) {
      document.body.classList.remove("is-cinema-solo");
    }
    if (ui.cinemaSoloRoomBtn) {
      ui.cinemaSoloRoomBtn.hidden = true;
    }
  }

  function openCinema() {
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return;
    }
    if (state.cinemaSolo && !state.inCall) {
      if (document.body) {
        document.body.classList.add("is-cinema-solo");
      }
      showScreen("cinema");
      if (ui.cinemaSoloRoomBtn) {
        ui.cinemaSoloRoomBtn.hidden = false;
      }
    }
    // Свёрнутый в комнате кинозал: возвращаем панель на экран, фильм при этом
    // уже играет — источник заново не применяем.
    state.cinemaMini = false;
    if (!state.cinemaOpen) {
      closeStage();
      state.cinemaOpen = true;
      if (ui.callMain) {
        ui.callMain.classList.add("is-cinema");
      }
      if (ui.cinemaPanel) {
        ui.cinemaPanel.classList.add("is-open");
        ui.cinemaPanel.setAttribute("aria-hidden", "false");
      }
      if (ui.cinemaToggleBtn) {
        ui.cinemaToggleBtn.classList.add("is-active");
      }
      window.clearInterval(cinemaDriftTimer);
      cinemaDriftTimer = window.setInterval(cinemaDriftTick, CINEMA_CHECK_INTERVAL);
      const pending = state.cinemaPending;
      state.cinemaPending = null;
      if (pending) {
        window.setTimeout(() => onCinemaLoad(pending), 120);
      }
      if (cinemaIsLeader() && state.cinemaSource.url) {
        startCinemaHeartbeat();
      }
    }
    if (ui.cinemaUrlInput && !ui.cinemaUrlInput.value && state.cinemaSource.link) {
      ui.cinemaUrlInput.value = state.cinemaSource.link;
    }
    // Свёрнутый кинозал держит поток на паузе: после открытия ползунок и
    // обновление времени должны снова идти (у зрителя — тоже).
    updateCinemaSeekUi();
    cinemaSeekTickerSync();
    updateCinemaRoleUi();
    renderCinemaTracks();
    syncMediaSession();
    collapseChatForWorkspace();
    // Фильм мог остаться на паузе, пока окно было свёрнуто или перекрыто.
    cinemaResumeAfterFocus();
  }

  function closeCinema() {
    // Совместный просмотр (комната, не автономный кинозал): сворачиваем только
    // окно кинозала, фильм продолжает идти — звук, поток и синхронизация с
    // участниками остаются. Останавливает фильм кнопка «Завершить просмотр».
    const keepPlaying = Boolean(
      state.inCall &&
        !state.leaving &&
        !state.cinemaSolo &&
        state.cinemaSource &&
        state.cinemaSource.url
    );
    state.cinemaOpen = false;
    state.cinemaMini = keepPlaying;
    // Окно выбора фильма не должно оставаться поверх закрытого кинозала.
    state.cinemaCatalogOpen = false;
    if (!keepPlaying) {
      window.clearInterval(cinemaDriftTimer);
      cinemaDriftTimer = 0;
    }
    // Кинозал свёрнут: часы полосы прогресса не крутятся вхолостую.
    cinemaSeekTickerStop();
    if (ui.callMain) {
      ui.callMain.classList.remove("is-cinema");
    }
    if (ui.cinemaPanel) {
      ui.cinemaPanel.classList.remove("is-open");
      ui.cinemaPanel.setAttribute("aria-hidden", "true");
    }
    if (ui.cinemaToggleBtn) {
      // Пока фильм идёт в свёрнутом окне, кнопка «Кинозал» остаётся активной.
      ui.cinemaToggleBtn.classList.toggle("is-active", keepPlaying);
    }
    const video = ui.cinemaVideo;
    // Если фильм уже показывается в мини-окне, пауза не нужна: панель кинозала
    // сворачивается, а просмотр продолжается в плавающем окне.
    const pipActive = Boolean(video) && document.pictureInPictureElement === video;
    if (!keepPlaying && video && !video.paused && !pipActive) {
      // Пауза при сворачивании не должна рассылаться как команда всем.
      cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
      video.pause();
    }
    if (state.cinemaFullscreen) {
      exitCinemaFullscreen();
    }
    if (state.cinemaSolo && !state.inCall) {
      // Свёрнутый автономный кинозал возвращает на главный экран.
      if (document.body) {
        document.body.classList.remove("is-cinema-solo");
      }
      if (ui.cinemaSoloRoomBtn) {
        ui.cinemaSoloRoomBtn.hidden = true;
      }
      showScreen("home");
    }
    syncMediaSession();
    restoreChatAfterWorkspace();
    if (keepPlaying) {
      showToast("Фильм продолжает играть — нажмите «Кинозал», чтобы вернуть окно");
    }
  }

  function toggleCinema() {
    if (!state.inCall && !state.cinemaSolo) {
      startCinemaSolo();
      return;
    }
    if (state.cinemaOpen) {
      closeCinema();
    } else {
      openCinema();
    }
  }
  function updateCinemaFullscreenButton() {
    const on = Boolean(state.cinemaFullscreen);
    if (ui.cinemaPanel) {
      ui.cinemaPanel.classList.toggle("is-fullscreen", on);
      ui.cinemaPanel.classList.toggle("cinema-is-fullscreen", on);
    }
    if (ui.cinemaStage) {
      ui.cinemaStage.classList.toggle("cinema-is-fullscreen", on);
    }
    if (document.body) {
      document.body.classList.toggle("is-cinema-fullscreen", on);
      document.body.classList.toggle("cinema-is-fullscreen", on);
    }
    // В полноэкранном режиме кнопка разворота видео не нужна.
    syncCinemaExpandUi();
    // Кадр подгоняется под экран: тонких полос по краям быть не должно.
    cinemaFitFullscreenFrame();
  }

  // Пропорции кадра и экрана совпадают почти точно (1920x1078 на 16:9 и
  // подобное): тогда кадр растягивается на весь экран (cover) с лёгким
  // компенсационным масштабом, иначе — обычный contain на чёрном фоне.
  const CINEMA_FIT_RATIO_TOLERANCE = 0.05;
  const CINEMA_FIT_SCALE = 1.003;

  function cinemaFullscreenActive() {
    return Boolean(state.cinemaFullscreen || document.fullscreenElement);
  }

  function cinemaFitFullscreenFrame() {
    const video = ui.cinemaVideo;
    const stage = ui.cinemaStage;
    const apply = (cover) => {
      const value = Boolean(cover);
      if (video) {
        // Лёгкий компенсационный масштаб убирает тонкие щели по краям кадра.
        video.style.setProperty("--cinema-fit-scale", String(CINEMA_FIT_SCALE));
        video.classList.toggle("is-fit-cover", value);
      }
      if (stage) {
        stage.classList.toggle("is-fit-cover", value);
      }
    };
    if (!cinemaFullscreenActive() || !video || !stage) {
      apply(false);
      return false;
    }
    const width = Number(video.videoWidth) || 0;
    const height = Number(video.videoHeight) || 0;
    if (!width || !height) {
      // Метаданные ещё не пришли — остаётся contain до следующей проверки.
      apply(false);
      return false;
    }
    const box = stage.getBoundingClientRect();
    const screenWidth =
      Math.round(Number(box.width) || 0) || window.innerWidth || screen.width || 0;
    const screenHeight =
      Math.round(Number(box.height) || 0) ||
      window.innerHeight ||
      screen.height ||
      0;
    if (!screenWidth || !screenHeight) {
      apply(false);
      return false;
    }
    const videoRatio = width / height;
    const screenRatio = screenWidth / screenHeight;
    const diff =
      Math.abs(videoRatio - screenRatio) / Math.max(videoRatio, screenRatio);
    const cover = diff <= CINEMA_FIT_RATIO_TOLERANCE;
    apply(cover);
    return cover;
  }

  // Нативный полноэкранный режим окна Windows через pywebview.
  // Возвращает фактическое состояние окна или null, если моста нет.
  async function desktopSetFullscreen(on) {
    const api = desktopFullscreenApi();
    if (!api) {
      return null;
    }
    try {
      if (typeof api.set_fullscreen === "function") {
        const value = await api.set_fullscreen(Boolean(on));
        return Boolean(value);
      }
      const value = await api.toggle_fullscreen();
      return Boolean(value);
    } catch (error) {
      return null;
    }
  }

  // Как в обычном видеоплеере: на весь экран разворачивается само видео —
  // без рамок, панелей и интерфейса. В приложении (WebView2) полноэкранный
  // элемент ограничен окном, поэтому окно Windows тоже разворачиваем без рамки.
  async function enterCinemaFullscreen() {
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return false;
    }
    if (!state.cinemaOpen) {
      openCinema();
    }
    if (state.cinemaFullscreen) {
      updateCinemaFullscreenButton();
      return true;
    }
    state.cinemaFullscreen = true;
    updateCinemaFullscreenButton();
    const video = ui.cinemaVideo;
    // Единый полноэкранный режим: разворачиваем не само видео (UA-стили
    // <video>:fullscreen дают тонкие полосы по краям), а контейнер плеера с
    // чёрной подложкой — кадр занимает весь экран.
    const targets = [ui.cinemaStage, ui.cinemaPanel, document.documentElement];
    for (let index = 0; index < targets.length; index += 1) {
      const element = targets[index];
      const request =
        element &&
        (element.requestFullscreen ||
          element.webkitRequestFullscreen ||
          element.msRequestFullscreen);
      if (!request) {
        continue;
      }
      try {
        await request.call(element);
        await desktopSetFullscreen(true);
        updateCinemaFullscreenButton();
        return true;
      } catch (error) {
        /* этот элемент не развернулся — пробуем следующий */
      }
    }
    if (video && typeof video.webkitEnterFullscreen === "function") {
      try {
        video.webkitEnterFullscreen();
        return true;
      } catch (error) {
        /* iPhone не разрешил полноэкранный режим */
      }
    }
    const native = await desktopSetFullscreen(true);
    if (native !== null) {
      updateCinemaFullscreenButton();
      return true;
    }
    showToast("Полноэкранный режим недоступен — кинозал развёрнут внутри окна");
    return state.cinemaFullscreen;
  }

  async function exitCinemaFullscreen() {
    if (!state.cinemaFullscreen && !document.fullscreenElement) {
      updateCinemaFullscreenButton();
      return false;
    }
    state.cinemaFullscreen = false;
    updateCinemaFullscreenButton();
    // Сначала выходим из полного экрана элемента (кнопка плеера или Esc),
    // затем возвращаем окно Windows в обычный размер.
    try {
      if (document.fullscreenElement) {
        if (document.exitFullscreen) {
          await document.exitFullscreen();
        } else if (document.webkitExitFullscreen) {
          document.webkitExitFullscreen();
        }
      }
    } catch (error) {
      /* уже вышли */
    }
    await desktopSetFullscreen(false);
    return false;
  }

  function toggleCinemaFullscreen() {
    return state.cinemaFullscreen ? exitCinemaFullscreen() : enterCinemaFullscreen();
  }

  // Мини-окно (Picture-in-Picture): на ПК — браузерное API, на смартфоне —
  // системное мини-окно Android через мост приложения. На узком мобильном
  // экране в браузере кнопка не нужна.
  function cinemaPipSupported() {
    if (androidPipBridge()) {
      return true;
    }
    return (
      typeof document !== "undefined" &&
      Boolean(document.pictureInPictureEnabled) &&
      !state.androidShell &&
      !state.mobile
    );
  }

  function cinemaPipActive() {
    return Boolean(
      state.cinemaPipNative ||
        (ui.cinemaVideo && document.pictureInPictureElement === ui.cinemaVideo)
    );
  }

  // Состояние системного мини-окна: приложение свёрнуто (true) или вернулось.
  function setCinemaPipNative(active) {
    const on = Boolean(active);
    if (document.body) {
      document.body.classList.toggle("is-cinema-pip", on);
    }
    state.cinemaPipNative = on;
    syncCinemaPipUi();
    syncCinemaExpandUi();
  }

  // MainActivity вызывает это при входе и выходе из системного мини-окна.
  window.garnySetPip = function (active) {
    setCinemaPipNative(active);
  };

  function syncCinemaPipUi() {
    const btn = ui.cinemaPipBtn;
    if (!btn) {
      return;
    }
    const video = ui.cinemaVideo;
    // Кнопка полезна, только когда фильм уже загружен и кадр готов к показу.
    const loaded =
      Boolean(state.cinemaSource.url) && Boolean(video) && video.readyState >= 1;
    btn.hidden = !cinemaPipSupported() || !loaded;
    const on = cinemaPipActive();
    btn.classList.toggle("is-active", on);
    btn.title = on ? "Выйти из мини-окна (P)" : "Картинка в картинке (P)";
    const label = btn.querySelector("span");
    if (label) {
      label.textContent = on ? "Обычное окно" : "Мини-окно";
    }
  }

  // Выход из мини-окна при закрытии фильма и звонка: иначе плавающее окно
  // осталось бы на экране поверх других программ.
  function closeCinemaPip() {
    if (state.cinemaPipNative) {
      setCinemaPipNative(false);
    }
    if (!document.pictureInPictureElement) {
      return;
    }
    try {
      const result = document.exitPictureInPicture();
      if (result && typeof result.catch === "function") {
        result.catch(() => {});
      }
    } catch (error) {
      /* окно уже закрыто */
    }
    syncCinemaPipUi();
  }

  async function toggleCinemaPip() {
    const video = ui.cinemaVideo;
    if (!cinemaPipSupported() || !video) {
      return false;
    }
    const shellPip = androidPipBridge();
    if (shellPip) {
      // Смартфон: сворачивает всё приложение в системное мини-окно.
      if (state.cinemaPipNative) {
        return false;
      }
      if (!(state.cinemaSource.url && video.readyState >= 1)) {
        return false;
      }
      let started = false;
      try {
        started = Boolean(shellPip.enterPip());
      } catch (error) {
        started = false;
      }
      if (!started) {
        showToast("Мини-окно недоступно для этого видео");
        syncCinemaPipUi();
        return false;
      }
      // Точное состояние придёт из MainActivity (window.garnySetPip), а кнопку
      // отмечаем сразу, чтобы интерфейс ответил на нажатие.
      setCinemaPipNative(true);
      return true;
    }
    try {
      if (document.pictureInPictureElement) {
        await document.exitPictureInPicture();
      } else if (state.cinemaSource.url && video.readyState >= 1) {
        video.disablePictureInPicture = false;
        await video.requestPictureInPicture();
      } else {
        return false;
      }
    } catch (error) {
      showToast("Мини-окно недоступно для этого видео");
      clientLog(
        "кинозал: мини-окно не открылось (" +
          String((error && error.message) || error) +
          ")"
      );
      syncCinemaPipUi();
      return false;
    }
    syncCinemaPipUi();
    return true;
  }

  function buildMediaUrl(fileId) {
    const url = fileUrl(fileId, "stream");
    if (url) {
      return url;
    }
    // Устаревший путь: мини-раздатчик 8001 на компьютере отправителя.
    const host = shareHost();
    if (!host || !state.sharePort || !fileId) {
      return "";
    }
    // IPv6-адрес в ссылке — в квадратных скобках, IPv4 остаётся как есть.
    return `https://${hostForUrl(host)}:${state.sharePort}/media/${encodeURIComponent(fileId)}`;
  }

  async function registerCinemaFile(path, name) {
    if (!cinemaCanPickFile()) {
      showToast("Фильм с компьютера может включить только хост комнаты");
      return false;
    }
    setCinemaStatus("Готовлю файл к раздаче…");
    let payload = null;
    try {
      const response = await fetch("/api/files/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, name: name || "" }),
      });
      payload = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
    } catch (error) {
      setCinemaStatus("");
      showToast(`Не удалось открыть файл: ${(error && error.message) || "ошибка"}`);
      return false;
    }
    state.sharePort = Number(payload && payload.sharePort) || state.sharePort;
    state.roomPort = Number(payload && payload.roomPort) || state.roomPort;
    announceCinemaFile(payload);
    const url = buildMediaUrl(payload.fileId);
    if (!url) {
      setCinemaStatus("");
      showToast("Сервер комнаты не выдал ссылку на видео");
      return false;
    }
    const info = await probeCinemaMedia(payload.fileId);
    const source = {
      kind: "video",
      provider: "room",
      fileId: payload.fileId,
      url,
      localUrl: `/api/files/${encodeURIComponent(payload.fileId)}/stream`,
      title: payload.name || name || "Локальный файл",
      transcode: Boolean(info && info.transcode),
      duration: Number(info && info.duration) || 0,
      audio: 0,
      audioTracks: (info && info.audioTracks) || [],
      subtitleTracks: (info && info.subtitleTracks) || [],
    };
    if (info && info.transcode) {
      setCinemaStatus("Сервер перекодирует фильм для браузера (MKV/HEVC/AC-3)…");
    }
    return loadCinemaSource(source, { source });
  }

  async function uploadCinemaFile(file) {
    if (!file) {
      return false;
    }
    if (!cinemaCanPickFile()) {
      showToast("Фильм с компьютера может включить только хост комнаты");
      return false;
    }
    setCinemaStatus("Готовлю файл к раздаче…");
    let payload = null;
    try {
      const query = `name=${encodeURIComponent(file.name || "video")}&kind=cinema`;
      const response = await fetch(`/api/files/upload?${query}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: file,
      });
      payload = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
    } catch (error) {
      setCinemaStatus("");
      showToast(`Не удалось загрузить видео: ${(error && error.message) || "ошибка"}`);
      return false;
    }
    state.sharePort = Number(payload && payload.sharePort) || state.sharePort;
    state.roomPort = Number(payload && payload.roomPort) || state.roomPort;
    announceCinemaFile(payload);
    const url = buildMediaUrl(payload.fileId);
    if (!url) {
      setCinemaStatus("");
      showToast("Сервер комнаты не выдал ссылку на видео");
      return false;
    }
    const info = await probeCinemaMedia(payload.fileId);
    const source = {
      kind: "video",
      provider: "room",
      fileId: payload.fileId,
      url,
      localUrl: `/api/files/${encodeURIComponent(payload.fileId)}/stream`,
      title: payload.name || file.name || "Локальный файл",
      transcode: Boolean(info && info.transcode),
      duration: Number(info && info.duration) || 0,
      audio: 0,
      audioTracks: (info && info.audioTracks) || [],
      subtitleTracks: (info && info.subtitleTracks) || [],
    };
    if (info && info.transcode) {
      setCinemaStatus("Сервер перекодирует фильм для браузера (MKV/HEVC/AC-3)…");
    }
    return loadCinemaSource(source, { source });
  }
  async function pickCinemaFile() {
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return;
    }
    if (!cinemaCanPickFile()) {
      showToast("Фильм с компьютера может включить только хост комнаты");
      return;
    }
    const api = desktopApi();
    if (api && typeof api.pick_file === "function") {
      let picked = null;
      try {
        picked = await api.pick_file();
      } catch (error) {
        picked = null;
      }
      const path = normalizePickedPath(picked);
      if (!path) {
        return;
      }
      await registerCinemaFile(path, "");
      return;
    }
    if (ui.cinemaFileInput) {
      ui.cinemaFileInput.click();
    } else {
      showToast("Выбор файлов недоступен в этом окне");
    }
  }

  // ------------------- Онлайн-каталог фильмов (кинозал) -------------------- //
  // Кнопка «Каталог» открывает окно выбора фильма поверх кинозала: сервер
  // комнаты ищет по открытым API Rutube, VK Видео, HDVB и Kodik, а клиент показывает
  // афиши, описание и включает выбранный фильм для всех участников. После
  // выбора окно закрывается — зритель возвращается в кинозал.
  // --- История каталога: последние запросы и открытые фильмы --- //
  const CINEMA_SEARCH_HISTORY_KEY = "cinema-search-history";
  const CINEMA_WATCH_HISTORY_KEY = "cinema-watch-history";
  const CINEMA_HISTORY_LIMIT = 12;
  // «Продолжить» имеет смысл, когда зритель ушёл дальше первых секунд и до
  // конца ещё осталось место: иначе фильм просто начнётся с нуля.
  const CINEMA_RESUME_MIN = 15;
  // Место просмотра пишем в историю не чаще раза в 5 секунд.
  const CINEMA_PROGRESS_EVERY = 5000;

  function cinemaHistoryLoad(key, limit) {
    try {
      const raw = localStorage.getItem(key);
      const rows = raw ? JSON.parse(raw) : [];
      return Array.isArray(rows) ? rows.filter(Boolean).slice(0, limit) : [];
    } catch (error) {
      return [];
    }
  }

  function cinemaHistorySave(key, rows) {
    try {
      localStorage.setItem(key, JSON.stringify(rows));
    } catch (error) {
      // Приватный режим или переполненное хранилище: история просто не сохранится.
    }
  }

  function cinemaSearchHistoryRemember(query) {
    const value = String(query || "").trim();
    if (value.length < 2) {
      return;
    }
    const rows = [value].concat(
      (state.cinemaSearchHistory || []).filter(
        (entry) => String(entry).toLowerCase() !== value.toLowerCase()
      )
    );
    state.cinemaSearchHistory = rows.slice(0, CINEMA_HISTORY_LIMIT);
    cinemaHistorySave(CINEMA_SEARCH_HISTORY_KEY, state.cinemaSearchHistory);
  }

  // Текущее место просмотра: секунда и длительность ролика (0 — неизвестна).
  function cinemaWatchProgress() {
    const video = ui.cinemaVideo;
    if (!video) {
      return { time: 0, duration: 0 };
    }
    const rawTime = Number(video.currentTime);
    const rawDuration = Number(video.duration);
    return {
      time: Number.isFinite(rawTime) && rawTime > 0 ? Math.round(rawTime) : 0,
      duration:
        Number.isFinite(rawDuration) && rawDuration > 0
          ? Math.round(rawDuration)
          : 0,
    };
  }

  function cinemaWatchHistoryRemember(item, choice, progress) {
    if (!item || !item.source || !item.id) {
      return;
    }
    const picked = choice || {};
    const place = progress || {};
    const key = `${item.source}:${item.id}`;
    const previous = (state.cinemaWatchHistory || []).find(
      (entry) => `${entry.source}:${entry.id}` === key
    );
    const row = {
      source: String(item.source),
      id: String(item.id),
      title: String(item.title || ""),
      year: String(item.year || ""),
      poster: String(item.poster || ""),
      // Вид тайтла: «Продолжить» из истории снова покажет «Фильм»/«Сериал».
      kind: String(item.kind || ""),
      // Последний выбранный вариант: по нему «Продолжить» открывает карточку
      // фильма сразу с нужной озвучкой, сезоном и серией.
      pick: String(picked.pick || ""),
      voice: String(picked.voice || ""),
      quality: String(picked.quality || ""),
      season: Number(picked.season) || 0,
      episode: Number(picked.episode) || 0,
      // Место просмотра: секунда, длительность и момент обновления. По ним
      // «Продолжить» перематывает фильм туда, где зритель остановился.
      time: Math.max(0, Math.round(Number(place.time) || 0)),
      duration: Math.max(0, Math.round(Number(place.duration) || 0)),
      updated: Number(place.updated) || Date.now(),
    };
    // Тот же вариант перезапустили без известного времени (например, после
    // перезагрузки страницы) — сохранённое место не теряем.
    if (!row.time && previous && String(previous.pick || "") === row.pick) {
      row.time = Math.max(0, Math.round(Number(previous.time) || 0));
      row.duration = Math.max(0, Math.round(Number(previous.duration) || 0));
    }
    const rows = [row].concat(
      (state.cinemaWatchHistory || []).filter(
        (entry) => `${entry.source}:${entry.id}` !== key
      )
    );
    state.cinemaWatchHistory = rows.slice(0, CINEMA_HISTORY_LIMIT);
    cinemaHistorySave(CINEMA_WATCH_HISTORY_KEY, state.cinemaWatchHistory);
    cinemaResumeRender();
  }

  // Место просмотра обновляется по ходу фильма: пишем его в запись истории
  // (раз в несколько секунд) и обновляем подпись кнопки «Продолжить».
  function cinemaWatchProgressStore(force) {
    const current = state.cinemaCurrent;
    if (!current || !current.source || !current.id) {
      return false;
    }
    const progress = cinemaWatchProgress();
    if (!progress.time && !progress.duration) {
      return false;
    }
    const rows = state.cinemaWatchHistory || [];
    const key = `${current.source}:${current.id}`;
    const index = rows.findIndex(
      (entry) => `${entry.source}:${entry.id}` === key
    );
    if (index < 0) {
      return false;
    }
    const row = rows[index];
    if (
      !force &&
      Number(row.time) === progress.time &&
      Number(row.duration) === progress.duration
    ) {
      return false;
    }
    rows[index] = Object.assign({}, row, {
      time: progress.time,
      duration: progress.duration,
      updated: Date.now(),
    });
    state.cinemaWatchHistory = rows;
    cinemaHistorySave(CINEMA_WATCH_HISTORY_KEY, rows);
    cinemaResumeRender();
    if (state.cinemaHistoryOpen) {
      cinemaHistoryRender();
    }
    return true;
  }

  // Сохранённый вариант просмотра: передаётся в карточку фильма, чтобы
  // «Продолжить» не сбрасывало озвучку, сезон, серию и место просмотра.
  function cinemaHistoryWanted(row) {
    if (!row) {
      return {};
    }
    return {
      pick: String(row.pick || ""),
      voice: String(row.voice || ""),
      quality: String(row.quality || ""),
      season: Number(row.season) || 0,
      episode: Number(row.episode) || 0,
      // Место просмотра: «Продолжить» начинается с сохранённой секунды.
      time: Math.max(0, Math.round(Number(row.time) || 0)),
      duration: Math.max(0, Math.round(Number(row.duration) || 0)),
    };
  }

  // Последний просмотр — то, что продолжит кнопка в шапке каталога.
  function cinemaResumeEntry() {
    const rows = state.cinemaWatchHistory || [];
    return rows.length ? rows[0] : null;
  }

  // Кнопка «Продолжить: Название · 12:34»: сразу видно, что и с какого места
  // включится. Пока смотреть нечего, кнопка скрыта.
  function cinemaResumeRender() {
    const button = ui.cinemaResumeBtn;
    const entry = cinemaResumeEntry();
    const show = Boolean(entry && entry.source && entry.id);
    if (button) {
      button.hidden = !show;
      button.title = show
        ? "Продолжить фильм с сохранённого места"
        : "";
    }
    if (!show) {
      if (ui.cinemaResumeLabel) {
        ui.cinemaResumeLabel.textContent = t("Продолжить");
      }
      return;
    }
    const name = [cinemaCleanTitle(entry.title), entry.year]
      .map((value) => String(value || "").trim())
      .filter(Boolean)
      .join(" · ");
    const seconds = Math.max(0, Math.round(Number(entry.time) || 0));
    const label =
      seconds >= CINEMA_RESUME_MIN && cinemaTime(seconds)
        ? `${name} · ${cinemaTime(seconds)}`
        : name;
    if (ui.cinemaResumeLabel) {
      ui.cinemaResumeLabel.textContent = t(`Продолжить: ${label}`);
    }
  }

  function cinemaResumePlay() {
    const entry = cinemaResumeEntry();
    if (!entry || !entry.source || !entry.id) {
      return false;
    }
    cinemaHistoryShow(false);
    return cinemaCatalogStart(entry, cinemaHistoryWanted(entry));
  }

  function cinemaHistoryRender() {
    const searchWrap = ui.cinemaSearchHistoryList;
    if (searchWrap) {
      searchWrap.textContent = "";
      const queries = state.cinemaSearchHistory || [];
      if (!queries.length) {
        const empty = document.createElement("span");
        empty.className = "cinema-history-empty";
        empty.textContent = t("Запросов пока нет");
        searchWrap.appendChild(empty);
      }
      queries.forEach((value) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "cinema-history-chip";
        chip.title = value;
        const label = document.createElement("span");
        label.textContent = value;
        chip.appendChild(label);
        chip.addEventListener("click", () => {
          if (ui.cinemaCatalogInput) {
            ui.cinemaCatalogInput.value = value;
          }
          cinemaHistoryShow(false);
          cinemaCatalogSearch({ query: value });
        });
        searchWrap.appendChild(chip);
      });
    }
    const watchWrap = ui.cinemaWatchHistoryList;
    if (watchWrap) {
      watchWrap.textContent = "";
      const rows = state.cinemaWatchHistory || [];
      if (!rows.length) {
        const empty = document.createElement("span");
        empty.className = "cinema-history-empty";
        empty.textContent = t("Просмотров пока нет");
        watchWrap.appendChild(empty);
      }
      rows.forEach((item) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "cinema-history-chip is-watch";
        const posterUrl = cinemaCatalogPosterUrl(item.poster);
        if (posterUrl) {
          const img = document.createElement("img");
          img.className = "cinema-history-poster";
          img.loading = "lazy";
          img.alt = "";
          img.src = posterUrl;
          img.addEventListener("error", () => img.remove());
          chip.appendChild(img);
        }
        const label = document.createElement("span");
        label.textContent = [cinemaCleanTitle(item.title), item.year]
          .map((value) => String(value || "").trim())
          .filter(Boolean)
          .join(" · ");
        // Подсказка показывает, с какой озвучки/серии продолжится фильм.
        const resume = [];
        if (item.voice) {
          resume.push(String(item.voice));
        }
        if (item.quality) {
          resume.push(String(item.quality));
        }
        if (item.season) {
          resume.push(`${t("Сезон")} ${item.season}`);
        }
        if (item.episode) {
          resume.push(`${t("Серия")} ${item.episode}`);
        }
        // Место просмотра: полоса прогресса на чипе и «12:34 / 45:00» рядом
        // с названием — видно, докуда фильм уже досмотрен.
        const watched = Math.max(0, Math.round(Number(item.time) || 0));
        const total = Math.max(0, Math.round(Number(item.duration) || 0));
        if (watched >= CINEMA_RESUME_MIN) {
          if (total > 0) {
            chip.classList.add("has-progress");
            chip.style.setProperty(
              "--cinema-progress",
              `${Math.max(1, Math.min(100, Math.round((watched / total) * 100)))}%`
            );
          }
          resume.push(
            total > 0
              ? `${cinemaTime(watched)} / ${cinemaTime(total)}`
              : cinemaTime(watched)
          );
        }
        chip.title = resume.length
          ? `${label.textContent} · ${t("Продолжить")}: ${resume.join(" · ")}`
          : label.textContent;
        chip.appendChild(label);
        if (watched >= CINEMA_RESUME_MIN) {
          const place = document.createElement("span");
          place.className = "cinema-history-place";
          place.textContent =
            total > 0
              ? `${cinemaTime(watched)} / ${cinemaTime(total)}`
              : cinemaTime(watched);
          chip.appendChild(place);
        }
        chip.addEventListener("click", () => {
          cinemaHistoryShow(false);
          cinemaCatalogStart(item, cinemaHistoryWanted(item));
        });
        watchWrap.appendChild(chip);
      });
    }
  }

  // Показ и скрытие панели истории внутри окна каталога.
  function cinemaHistoryShow(visible) {
    state.cinemaHistoryOpen = Boolean(visible);
    if (ui.cinemaHistoryBtn) {
      ui.cinemaHistoryBtn.classList.toggle("is-active", state.cinemaHistoryOpen);
      ui.cinemaHistoryBtn.setAttribute(
        "aria-pressed",
        state.cinemaHistoryOpen ? "true" : "false"
      );
    }
    if (ui.cinemaCatalogWindow) {
      ui.cinemaCatalogWindow.classList.toggle("is-history", state.cinemaHistoryOpen);
    }
    if (ui.cinemaHistory) {
      ui.cinemaHistory.hidden = !state.cinemaHistoryOpen;
    }
    if (state.cinemaHistoryOpen) {
      cinemaHistoryRender();
    }
  }

  function cinemaHistoryToggle() {
    cinemaHistoryShow(!state.cinemaHistoryOpen);
    return state.cinemaHistoryOpen;
  }

  function cinemaSearchHistoryClear() {
    state.cinemaSearchHistory = [];
    cinemaHistorySave(CINEMA_SEARCH_HISTORY_KEY, []);
    cinemaHistoryRender();
  }

  function cinemaWatchHistoryClear() {
    state.cinemaWatchHistory = [];
    cinemaHistorySave(CINEMA_WATCH_HISTORY_KEY, []);
    cinemaHistoryRender();
    cinemaResumeRender();
  }

  function cinemaCatalogSync() {
    const guestViewer = cinemaViewerMode();
    const locked = cinemaIsLockedViewer();
    const visible =
      Boolean(state.cinemaCatalogOpen) &&
      !locked &&
      !guestViewer &&
      Boolean(ui.cinemaCatalog);
    if (ui.cinemaCatalog) {
      ui.cinemaCatalog.hidden = !visible;
    }
    if (ui.cinemaCatalogBtn) {
      ui.cinemaCatalogBtn.classList.toggle("is-active", visible);
    }
    // Окно не показать, если фильм уже включил другой участник или зритель
    // не хост (например, ведущий сменился во время звонка). Сбрасываем флаг
    // и говорим причину, чтобы кнопка «Каталог» не выглядела «мёртвой».
    if (state.cinemaCatalogOpen && !visible) {
      state.cinemaCatalogOpen = false;
      cinemaDetailsHide();
      cinemaHistoryShow(false);
      if (locked) {
        showToast(
          `Фильм включил ${state.cinemaLeaderName || "ведущий"} — смотреть можно, менять нельзя`
        );
      } else if (guestViewer && cinemaAvailable()) {
        showToast("Каталог открывается у того, кто создал комнату");
      }
    }
    return visible;
  }

  // Убирает ведущие технические пометки площадок вида «[18-2] /», «(18+) /»,
  // «1-2 /»: в карточке и шапке остаётся только настоящее название фильма.
  function cinemaCleanTitle(value) {
    const text = String(value || "").trim();
    const cleaned = text
      .replace(/^(?:\[[^\]]*\]|\([^)]*\)|\d+\s*[-–—]\s*\d+)\s*\/\s*/, "")
      .trim();
    return cleaned || text;
  }

  // Название источника каталога по его id (для бейджа карточки и MediaSession).
  function cinemaSourceTitle(sourceId) {
    const rows = state.cinemaCatalogSources || [];
    const row = rows.find((entry) => String(entry.id) === String(sourceId));
    return t(String((row && row.title) || sourceId || ""));
  }

  function cinemaCatalogPosterUrl(url) {
    const value = String(url || "").trim();
    if (!value) {
      return "";
    }
    return `/api/cinema/poster?url=${encodeURIComponent(value)}`;
  }

  // --- Избранные фильмы каталога --- //
  // Список хранится дважды: на сервере (cinema-favorites.json рядом с
  // настройками — переживает перезапуск и общий для всех вкладок) и в
  // localStorage (копия на случай, если сервер недоступен). Гость, открывший
  // ссылку в браузере, держит избранное только у себя: на сервер хоста он
  // не пишет.
  const CINEMA_FAVORITES_KEY = "cinema-favorites";
  const CINEMA_FAVORITES_LIMIT = 200;

  function cinemaFavoriteKey(item) {
    if (!item || !item.source || !item.id) {
      return "";
    }
    return `${item.source}:${item.id}`;
  }

  // Карточка избранного: только те поля, что нужны, чтобы показать фильм
  // снова в сетке каталога и открыть его детали.
  function cinemaFavoriteRow(item, added) {
    if (!item || !item.source || !item.id) {
      return null;
    }
    return {
      source: String(item.source),
      id: String(item.id),
      title: String(item.title || ""),
      year: String(item.year || ""),
      genre: String(item.genre || ""),
      rating: String(item.rating || ""),
      poster: String(item.poster || ""),
      kind: String(item.kind || ""),
      link: String(item.link || ""),
      overview: String(item.overview || ""),
      voice: String(item.voice || ""),
      note: String(item.note || ""),
      duration: Number(item.duration) || 0,
      published_ts: Number(item.published_ts) || 0,
      views: Number(item.views) || 0,
      added: Number(added) || Number(item.added) || Date.now(),
    };
  }

  function cinemaFavoriteHas(item) {
    const key = cinemaFavoriteKey(item);
    if (!key) {
      return false;
    }
    return (state.cinemaFavorites || []).some(
      (row) => cinemaFavoriteKey(row) === key
    );
  }

  function cinemaFavoritesLoad() {
    const rows = cinemaHistoryLoad(CINEMA_FAVORITES_KEY, CINEMA_FAVORITES_LIMIT);
    state.cinemaFavorites = rows.map((row) => cinemaFavoriteRow(row)).filter(Boolean);
    return state.cinemaFavorites;
  }

  function cinemaFavoritesSave() {
    cinemaHistorySave(CINEMA_FAVORITES_KEY, state.cinemaFavorites || []);
  }

  // Отправка списка на сервер: сервер чистит поля и возвращает то, что реально
  // сохранил, — им и заменяем локальную копию.
  async function cinemaFavoritesPush() {
    if (state.guestView) {
      return state.cinemaFavorites;
    }
    try {
      const response = await fetch("/api/cinema/favorites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ items: state.cinemaFavorites || [] }),
      });
      const payload = await response.json().catch(() => null);
      if (response.ok && payload && Array.isArray(payload.items)) {
        state.cinemaFavorites = payload.items
          .map((row) => cinemaFavoriteRow(row))
          .filter(Boolean);
        cinemaFavoritesSave();
      }
    } catch (error) {
      // Сервер недоступен: список остаётся в localStorage.
    }
    return state.cinemaFavorites;
  }

  // Загрузка списка с сервера при открытии окна каталога: серверный список
  // главнее, а записи, добавленные локально до ответа, докладываются наверх.
  async function cinemaFavoritesSync() {
    if (state.guestView) {
      return state.cinemaFavorites;
    }
    try {
      const response = await fetch("/api/cinema/favorites");
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload || !Array.isArray(payload.items)) {
        return state.cinemaFavorites;
      }
      const rows = payload.items.map((row) => cinemaFavoriteRow(row)).filter(Boolean);
      const known = {};
      rows.forEach((row) => {
        known[cinemaFavoriteKey(row)] = true;
      });
      const extra = (state.cinemaFavorites || []).filter(
        (row) => !known[cinemaFavoriteKey(row)]
      );
      state.cinemaFavorites = rows.concat(extra).slice(0, CINEMA_FAVORITES_LIMIT);
      cinemaFavoritesSave();
      cinemaFavoritesRefresh();
      if (state.cinemaFavoritesOpen) {
        cinemaCatalogRender();
      }
      if (extra.length) {
        cinemaFavoritesPush();
      }
    } catch (error) {
      // Сервер недоступен — остаётся копия из localStorage.
    }
    return state.cinemaFavorites;
  }

  // Перерисовка всех «закладочных» подписей: карточки сетки, детали, чип.
  function cinemaFavoritesRefresh() {
    if (ui.cinemaCatalogGrid) {
      Array.from(ui.cinemaCatalogGrid.querySelectorAll(".cinema-card")).forEach(
        (card) => {
          const button = card.querySelector(".cinema-card-fav");
          if (!button) {
            return;
          }
          const active = cinemaFavoriteHas({
            source: card.dataset.source,
            id: card.dataset.id,
          });
          button.classList.toggle("is-active", active);
          button.setAttribute("aria-pressed", active ? "true" : "false");
          const label = t(active ? "Убрать из избранного" : "В избранное");
          button.title = label;
          button.setAttribute("aria-label", label);
        }
      );
    }
    cinemaFavoritesRender();
    cinemaDetailsFavRender();
  }

  // Чип «Избранное» в окне каталога: класс, счётчик и состояние вкладки.
  function cinemaFavoritesRender() {
    const bar = ui.cinemaCatalogFavbar;
    if (bar) {
      bar.hidden = false;
    }
    const chip = ui.cinemaCatalogFavoriteChip;
    const open = Boolean(state.cinemaFavoritesOpen);
    if (chip) {
      chip.classList.toggle("is-active", open);
      chip.setAttribute("aria-pressed", open ? "true" : "false");
    }
    if (ui.cinemaCatalogFavoriteCount) {
      const total = (state.cinemaFavorites || []).length;
      ui.cinemaCatalogFavoriteCount.textContent = total ? String(total) : "";
      ui.cinemaCatalogFavoriteCount.hidden = !total;
    }
  }

  // Кнопка-закладка в деталях фильма: подсвечена, если фильм уже в избранном.
  function cinemaDetailsFavRender() {
    const button = ui.cinemaDetailsFav;
    if (!button) {
      return;
    }
    const picked = state.cinemaCatalogPick;
    const active = Boolean(picked && picked.item) && cinemaFavoriteHas(picked.item);
    button.classList.toggle("is-active", active);
    button.setAttribute("aria-pressed", active ? "true" : "false");
    const label = t(active ? "Убрать из избранного" : "В избранное");
    button.title = label;
    button.setAttribute("aria-label", label);
  }

  // Клик по закладке: фильм добавляется в избранное или убирается оттуда.
  function cinemaFavoriteToggle(item) {
    const row = cinemaFavoriteRow(item);
    if (!row) {
      return false;
    }
    const key = cinemaFavoriteKey(row);
    const rows = state.cinemaFavorites || [];
    const exists = rows.some((entry) => cinemaFavoriteKey(entry) === key);
    if (exists) {
      state.cinemaFavorites = rows.filter(
        (entry) => cinemaFavoriteKey(entry) !== key
      );
    } else {
      state.cinemaFavorites = [row].concat(rows).slice(0, CINEMA_FAVORITES_LIMIT);
    }
    cinemaFavoritesSave();
    const name = cinemaCleanTitle(row.title) || t("Фильм");
    showToast(
      exists
        ? `Убрано из избранного: «${name}»`
        : `Добавлено в избранное: «${name}»`
    );
    cinemaFavoritesRefresh();
    // Открытая вкладка «Избранное» показывает актуальный список.
    if (state.cinemaFavoritesOpen) {
      cinemaCatalogRender();
    }
    cinemaFavoritesPush();
    return !exists;
  }

  // Вкладка «Избранное» закрывается без перерисовки сетки: вызывающий код
  // (поиск, витрина, детали) сам обновит окно.
  function cinemaFavoritesStandDown() {
    state.cinemaFavoritesOpen = false;
    if (ui.cinemaCatalogWindow) {
      ui.cinemaCatalogWindow.classList.remove("is-favorites");
    }
    cinemaFavoritesRender();
  }

  // Показ вкладки «Избранное»: сетка показывает только сохранённые фильмы,
  // поиск и фильтры уступают ей место (правила в styles.css).
  function cinemaFavoritesShow(visible) {
    const next = Boolean(visible);
    if (!next) {
      cinemaFavoritesStandDown();
      cinemaCatalogRender();
      return false;
    }
    if (!state.cinemaFavoritesOpen) {
      state.cinemaFavoritesOpen = true;
      if (ui.cinemaCatalogWindow) {
        ui.cinemaCatalogWindow.classList.add("is-favorites");
      }
      // Детали и история место вкладке уступают.
      cinemaHistoryShow(false);
      cinemaDetailsHide();
    }
    cinemaFavoritesRender();
    cinemaCatalogRender();
    return state.cinemaFavoritesOpen;
  }

  function cinemaFavoritesToggle() {
    return cinemaFavoritesShow(!state.cinemaFavoritesOpen);
  }

  async function cinemaCatalogLoadSources() {
    try {
      const response = await fetch("/api/cinema/catalog/sources");
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        return;
      }
      const rows = Array.isArray(payload.sources) ? payload.sources : [];
      state.cinemaCatalogSources = rows.filter(
        (row) => row && row.id && row.enabled !== false
      );
    } catch (error) {
      state.cinemaCatalogSources = [];
    }
  }

  // --- Метаданные карточки каталога: вид, длительность, дата, просмотры --- //
  // Строки собираются из того, что отдал источник: если поля нет, подпись
  // просто не показывается (HDVB и Kodik не отдают дату и просмотры).
  // Виды карточки каталога: фильм, сериал, мультфильм и аниме.
  const CINEMA_KIND_IDS = ["movie", "serial", "cartoon", "anime"];
  const CINEMA_KIND_TITLES = {
    movie: "Фильм",
    serial: "Сериал",
    cartoon: "Мультфильм",
    anime: "Аниме",
  };
  // Чипы видов в каталоге: «Все» показывает все виды.
  const CINEMA_KIND_CHIPS = [
    { id: "", title: "Все" },
    { id: "movie", title: "Фильмы" },
    { id: "serial", title: "Сериалы" },
    { id: "cartoon", title: "Мультфильмы" },
    { id: "anime", title: "Аниме" },
  ];
  // Режимы витрины Rutube: популярное по просмотрам и новинки по году.
  const CINEMA_MODE_CHIPS = [
    { id: "popular", title: "Популярное" },
    { id: "new", title: "Новинки" },
  ];
  // Витрина отдаёт 100 карточек за раз: кнопка «Показать ещё» просит следующую
  // сотню, пока сервер не упрётся в свой потолок (все четыре полки Rutube).
  const CINEMA_FEATURED_PAGE = 100;
  const CINEMA_FEATURED_LIMIT_MAX = 400;

  function cinemaKindOf(item) {
    const raw = String((item && item.kind) || "").trim().toLowerCase();
    return CINEMA_KIND_IDS.indexOf(raw) >= 0 ? raw : "movie";
  }

  function cinemaKindLabel(item) {
    const kind = cinemaKindOf(item);
    return t(CINEMA_KIND_TITLES[kind] || "Фильм");
  }

  function cinemaCardKindBadge(item) {
    const kind = cinemaKindOf(item);
    const badge = document.createElement("span");
    badge.className = "cinema-card-kind is-" + kind;
    badge.textContent = cinemaKindLabel(item);
    return badge;
  }

  // Русское склонение по числу: 1 серия / 2 серии / 13 серий.
  function cinemaPlural(count, one, few, many) {
    const tail = Math.abs(Math.round(Number(count) || 0)) % 100;
    if (tail > 10 && tail < 20) {
      return many;
    }
    const last = tail % 10;
    if (last === 1) {
      return one;
    }
    if (last >= 2 && last <= 4) {
      return few;
    }
    return many;
  }

  // Подпись плейлиста: «Плейлист · 13 серий» (для английского — EN_RULES).
  function cinemaPlaylistLabel(count) {
    const total = Math.max(0, Math.round(Number(count) || 0));
    if (total < 2) {
      return "";
    }
    const word = cinemaPlural(total, "серия", "серии", "серий");
    return t(`Плейлист · ${total} ${word}`);
  }

  // Подпись плейлиста у карточки: только у карточки, собранной из серий.
  function cinemaPlaylistText(item) {
    if (!item || !item.playlist) {
      return "";
    }
    return cinemaPlaylistLabel(item.episodes);
  }

  // Время серии для списка: 614 с → «10:14», 3723 с → «1:02:03».
  function cinemaEpisodeClock(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (!total) {
      return "";
    }
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const rest = String(total % 60).padStart(2, "0");
    if (hours > 0) {
      return `${hours}:${String(minutes).padStart(2, "0")}:${rest}`;
    }
    return `${minutes}:${rest}`;
  }

  // Длительность подписью: 5520 с → «1 ч 32 мин», 2400 с → «40 мин».
  // Готовая русская строка прогоняется через t(): на английском её меняют
  // правила EN_RULES («1 h 32 min», «40 min»).
  function cinemaHumanDuration(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (!total) {
      return "";
    }
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    if (hours > 0) {
      return minutes > 0
        ? t(`${hours} ч ${minutes} мин`)
        : t(`${hours} ч`);
    }
    return minutes > 0 ? t(`${minutes} мин`) : t("меньше минуты");
  }

  // Просмотры подписью: 1 250 000 → «1,3 млн просмотров», 12 500 → «13 тыс. просмотров».
  function cinemaHumanViews(views) {
    const total = Math.max(0, Math.round(Number(views) || 0));
    if (!total) {
      return "";
    }
    if (total >= 1000000) {
      const value = (total / 1000000).toFixed(1).replace(".", ",").replace(",0", "");
      return t(`${value} млн просмотров`);
    }
    if (total >= 1000) {
      const value = Math.round(total / 1000);
      return t(`${value} тыс. просмотров`);
    }
    return t(`${total} просмотров`);
  }

  // Дата публикации: unix-время (секунды) → «25.05.2026».
  function cinemaHumanDate(ts) {
    const total = Math.round(Number(ts) || 0);
    if (total <= 0) {
      return "";
    }
    const date = new Date(total > 1000000000000 ? total : total * 1000);
    if (Number.isNaN(date.getTime())) {
      return "";
    }
    const pad = (value) => String(value).padStart(2, "0");
    return `${pad(date.getDate())}.${pad(date.getMonth() + 1)}.${date.getFullYear()}`;
  }

  // Дата заливки на сайт для карточки: «залито 04.10.2024».
  // Готовая русская строка прогоняется через t(): на английском её меняет
  // правило EN_RULES («uploaded 04.10.2024»).
  function cinemaHumanUploadDate(ts) {
    const date = cinemaHumanDate(ts);
    return date ? t(`залито ${date}`) : "";
  }

  // Просмотры на сайте коротко, для карточки: 1 250 000 → «1,3 млн просм.»,
  // 12 500 → «13 тыс. просм.», 450 → «450 просм.». Полная подпись
  // («1,3 млн просмотров») остаётся в панели деталей.
  function cinemaHumanViewsShort(views) {
    const total = Math.max(0, Math.round(Number(views) || 0));
    if (!total) {
      return "";
    }
    if (total >= 1000000) {
      const value = (total / 1000000).toFixed(1).replace(".", ",").replace(",0", "");
      return t(`${value} млн просм.`);
    }
    if (total >= 1000) {
      return t(`${Math.round(total / 1000)} тыс. просм.`);
    }
    return t(`${total} просм.`);
  }

  // Озвучка бейджем карточки: «Дубляж» → «Dubbed» (EN_TEXT), студии
  // («LostFilm», «AniLibria», «RHS») остаются как есть.
  function cinemaVoiceBadge(item) {
    const voice = String((item && item.voice) || "").trim();
    if (!voice) {
      return null;
    }
    const badge = document.createElement("span");
    badge.className = "cinema-card-voice";
    badge.textContent = t(voice);
    badge.title = `${t("Озвучка")}: ${badge.textContent}`;
    return badge;
  }

  // Панель сортировки и фильтра: значения из state — в элементы окна.
  // В витрине вместо сортировки и фильтра трейлеров видны выборы года и
  // жанра, а чипы источников скрываются: витрину отдаёт только Kodik.
  function cinemaCatalogSyncControls() {
    const showcase = Boolean(state.cinemaCatalogFeatured);
    if (ui.cinemaCatalogWindow) {
      ui.cinemaCatalogWindow.classList.toggle("is-featured", showcase);
    }
    if (ui.cinemaCatalogSortWrap) {
      ui.cinemaCatalogSortWrap.hidden = showcase;
    }
    if (ui.cinemaCatalogNoTrailers) {
      ui.cinemaCatalogNoTrailers.hidden = showcase;
    }
    if (ui.cinemaCatalogYearWrap) {
      ui.cinemaCatalogYearWrap.hidden = !showcase;
    }
    if (ui.cinemaCatalogGenreWrap) {
      ui.cinemaCatalogGenreWrap.hidden = !showcase;
    }
    if (ui.cinemaCatalogChips) {
      ui.cinemaCatalogChips.hidden = showcase;
    }
    if (ui.cinemaCatalogYear) {
      ui.cinemaCatalogYear.value = String(state.cinemaCatalogDecade || "");
    }
    if (ui.cinemaCatalogGenre) {
      ui.cinemaCatalogGenre.value = String(state.cinemaCatalogGenre || "");
    }
    if (ui.cinemaCatalogSort) {
      ui.cinemaCatalogSort.value = String(state.cinemaCatalogSort || "fresh");
    }
    if (ui.cinemaCatalogNoTrailers) {
      const active = Boolean(state.cinemaCatalogNoTrailers);
      ui.cinemaCatalogNoTrailers.classList.toggle("is-active", active);
      ui.cinemaCatalogNoTrailers.setAttribute("aria-pressed", active ? "true" : "false");
    }
  }

  function cinemaCatalogRenderChips() {
    const wrap = ui.cinemaCatalogChips;
    if (!wrap) {
      return;
    }
    wrap.textContent = "";
    const rows = [{ id: "", title: "Все источники" }].concat(
      state.cinemaCatalogSources || []
    );
    rows.forEach((row) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "cinema-chip";
      chip.dataset.source = String(row.id || "");
      chip.textContent = t(String(row.title || row.id || "Все источники"));
      if (row.note) {
        chip.title = t(String(row.note));
      }
      if (String(row.id || "") === String(state.cinemaCatalogSource || "")) {
        chip.classList.add("is-active");
      }
      chip.addEventListener("click", () => {
        state.cinemaCatalogSource = String(row.id || "");
        cinemaCatalogRenderChips();
        if (state.cinemaCatalogQuery) {
          cinemaCatalogSearch();
        }
      });
      wrap.appendChild(chip);
    });
  }

  // Чипы витрины: «Популярное» и «Новинки». Видны только при пустом поле
  // поиска — в поиске порядок задаёт панель сортировки.
  function cinemaCatalogRenderModes() {
    const wrap = ui.cinemaCatalogModes;
    if (!wrap) {
      return;
    }
    wrap.textContent = "";
    wrap.hidden = !state.cinemaCatalogFeatured;
    if (!state.cinemaCatalogFeatured) {
      return;
    }
    CINEMA_MODE_CHIPS.forEach((row) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "cinema-chip cinema-mode-chip";
      chip.dataset.mode = String(row.id);
      chip.textContent = t(String(row.title));
      if (String(row.id) === String(state.cinemaCatalogMode || "popular")) {
        chip.classList.add("is-active");
      }
      chip.addEventListener("click", () => {
        if (String(state.cinemaCatalogMode || "") === String(row.id)) {
          return;
        }
        state.cinemaCatalogMode = String(row.id);
        cinemaCatalogRenderModes();
        cinemaCatalogLoadFeatured();
      });
      wrap.appendChild(chip);
    });
  }

  // Чипы видов: в витрине — все четыре вида, в поиске — только те, что
  // встретились в выдаче (один вид — строку прячем совсем).
  function cinemaCatalogKindRows() {
    if (state.cinemaCatalogFeatured) {
      return CINEMA_KIND_CHIPS.slice();
    }
    const counts = state.cinemaCatalogKindCounts || {};
    const active = String(state.cinemaCatalogKind || "");
    const present = CINEMA_KIND_CHIPS.filter(
      (row) =>
        row.id && (Number(counts[row.id]) > 0 || String(row.id) === active)
    );
    if (!active && present.length <= 1) {
      return [];
    }
    return [{ id: "", title: "Все" }].concat(present);
  }

  function cinemaCatalogRenderKinds() {
    const wrap = ui.cinemaCatalogKinds;
    if (!wrap) {
      return;
    }
    wrap.textContent = "";
    const rows = cinemaCatalogKindRows();
    wrap.hidden = !rows.length;
    rows.forEach((row) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "cinema-chip cinema-kind-chip";
      chip.dataset.kind = String(row.id || "");
      chip.textContent = t(String(row.title || "Все"));
      if (String(row.id || "") === String(state.cinemaCatalogKind || "")) {
        chip.classList.add("is-active");
      }
      chip.addEventListener("click", () => {
        state.cinemaCatalogKind = String(row.id || "");
        cinemaCatalogRenderKinds();
        if (state.cinemaCatalogFeatured) {
          cinemaCatalogLoadFeatured();
        } else if (state.cinemaCatalogQuery) {
          cinemaCatalogSearch();
        }
      });
      wrap.appendChild(chip);
    });
  }

  // Плейлист — карточка, собранная из серий: источник отдаёт playlist: true
  // и число серий. Сервер уже поднимает такие карточки наверх, но порядок
  // повторяется и здесь: история просмотров и тестовые данные приходят
  // готовым списком, без серверной сортировки.
  function cinemaCatalogIsPlaylist(item) {
    if (!item) {
      return false;
    }
    if (item.playlist === true || item.playlist_id) {
      return true;
    }
    const episodes = Number(item.episodes || item.episodes_count || 0);
    return episodes > 1;
  }

  // Плейлисты всегда идут первыми, остальные карточки — в порядке сервера
  // (свежие, популярные, рейтинг, название). Порядок внутри групп сохраняется.
  function cinemaCatalogOrdered(items) {
    const rows = Array.isArray(items) ? items : [];
    const playlist = [];
    const single = [];
    rows.forEach((item) => {
      (cinemaCatalogIsPlaylist(item) ? playlist : single).push(item);
    });
    return playlist.concat(single);
  }

  // Карточка фильма в сетке каталога: постер, название, метаданные, факты,
  // бейджи и кнопки в уголках: закладка «В избранное» слева и лупа «Искать по
  // названию» справа (лупа — только у карточек витрины). Разметка — div с
  // role="button": внутри карточки живут свои кнопки, вложенные <button> в
  // <button> недопустимы. Геометрия карточки осталась прежней: кнопки лежат
  // поверх карточки и раскладку не двигают.
  function cinemaCatalogCard(item) {
    if (!item || !item.source || !item.id) {
      return null;
    }
    const card = document.createElement("div");
    card.className = "cinema-card";
    card.setAttribute("role", "button");
    card.tabIndex = 0;
    card.dataset.source = String(item.source);
    card.dataset.id = String(item.id);
    card.title = item.link || item.title || "";
    const posterUrl = cinemaCatalogPosterUrl(item.poster);
    if (posterUrl) {
      const img = document.createElement("img");
      img.className = "cinema-card-poster";
      img.loading = "lazy";
      img.alt = "";
      img.src = posterUrl;
      img.addEventListener("error", () => {
        img.classList.add("is-empty");
      });
      card.appendChild(img);
    } else {
      const stub = document.createElement("span");
      stub.className = "cinema-card-poster is-empty";
      card.appendChild(stub);
    }
    const info = document.createElement("span");
    info.className = "cinema-card-info";
    const title = document.createElement("span");
    title.className = "cinema-card-title";
    title.textContent = cinemaCleanTitle(item.title);
    info.appendChild(title);
    // Строка «год · жанр · рейтинг · длительность»: что есть из метаданных,
    // то и показываем (длительность приходит в секундах).
    const meta = [
      item.year,
      item.genre,
      item.rating ? `★ ${item.rating}` : "",
      cinemaHumanDuration(item.duration),
    ]
      .map((value) => String(value || "").trim())
      .filter(Boolean);
    if (meta.length) {
      const metaRow = document.createElement("span");
      metaRow.className = "cinema-card-meta";
      metaRow.textContent = meta.join(" · ");
      info.appendChild(metaRow);
    }
    // Факты карточки: когда ролик залит на сайт и сколько у него просмотров.
    // Источники, которые этих полей не отдают (HDVB, Kodik), строку не
    // показывают — карточка остаётся прежней.
    const facts = [
      cinemaHumanUploadDate(item.published_ts),
      cinemaHumanViewsShort(item.views),
    ]
      .map((value) => String(value || "").trim())
      .filter(Boolean);
    if (facts.length) {
      const factsRow = document.createElement("span");
      factsRow.className = "cinema-card-facts";
      factsRow.textContent = facts.join(" · ");
      info.appendChild(factsRow);
    }
    // Нижняя строка: «Фильм»/«Сериал», «Плейлист · N серий», озвучка и
    // название источника — по ним видно, что это за тайтл и откуда он.
    const tags = document.createElement("span");
    tags.className = "cinema-card-tags";
    tags.appendChild(cinemaCardKindBadge(item));
    const playlistLabel = cinemaPlaylistText(item);
    if (playlistLabel) {
      const playlist = document.createElement("span");
      playlist.className = "cinema-card-playlist";
      playlist.textContent = playlistLabel;
      tags.appendChild(playlist);
    }
    const voiceBadge = cinemaVoiceBadge(item);
    if (voiceBadge) {
      tags.appendChild(voiceBadge);
    }
    const badge = document.createElement("span");
    badge.className = "cinema-card-badge";
    badge.textContent = cinemaSourceTitle(item.source);
    tags.appendChild(badge);
    info.appendChild(tags);
    // Описание в карточке не показываем: оно раскрывается в панели деталей,
    // чтобы в выдаче помещалось больше фильмов.
    card.appendChild(info);
    // Закладка «В избранное»: уголок постера, клик не открывает карточку.
    const fav = document.createElement("button");
    fav.type = "button";
    fav.className = "cinema-card-fav";
    const marked = cinemaFavoriteHas(item);
    fav.classList.toggle("is-active", marked);
    fav.setAttribute("aria-pressed", marked ? "true" : "false");
    fav.title = t(marked ? "Убрать из избранного" : "В избранное");
    fav.setAttribute("aria-label", fav.title);
    const favIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    favIcon.setAttribute("class", "icon");
    const favUse = document.createElementNS("http://www.w3.org/2000/svg", "use");
    favUse.setAttribute("href", "#i-bookmark");
    favIcon.appendChild(favUse);
    fav.appendChild(favIcon);
    fav.addEventListener("click", (event) => {
      event.stopPropagation();
      cinemaFavoriteToggle(item);
    });
    card.appendChild(fav);
    // Витрина: карточка открывает сам фильм по его источнику и id, а лупа в
    // правом верхнем углу отправляет название в поиск по всем источникам
    // (нужно, когда у источника в витрине только афиша, как у Kodik).
    const showcase = Boolean(state.cinemaCatalogFeatured && !state.cinemaFavoritesOpen);
    if (showcase) {
      const search = document.createElement("button");
      search.type = "button";
      search.className = "cinema-card-search";
      search.title = t("Искать по названию");
      search.setAttribute("aria-label", search.title);
      const searchIcon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      searchIcon.setAttribute("class", "icon");
      const searchUse = document.createElementNS("http://www.w3.org/2000/svg", "use");
      searchUse.setAttribute("href", "#i-search");
      searchIcon.appendChild(searchUse);
      search.appendChild(searchIcon);
      search.addEventListener("click", (event) => {
        event.stopPropagation();
        cinemaCatalogShowcasePick(item);
      });
      card.appendChild(search);
    }
    // Карточка витрины открывает детали фильма по источнику и id (если
    // источник не отдал варианты — ищет по названию), карточка выдачи и
    // вкладки «Избранное» — детали, как и раньше.
    const open = () => {
      if (showcase) {
        cinemaCatalogShowcaseOpen(item);
      } else {
        cinemaCatalogStart(item);
      }
    };
    card.addEventListener("click", open);
    card.addEventListener("keydown", (event) => {
      if (event.target && event.target !== card) {
        return;
      }
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        open();
      }
    });
    return card;
  }

  function cinemaCatalogRender() {
    const grid = ui.cinemaCatalogGrid;
    // Догрузка «Показать ещё» перерисовывает сетку целиком: позицию скролла
    // запоминаем и возвращаем, иначе список прыгает к первой карточке.
    const keepScroll = Boolean(state.cinemaCatalogKeepScroll);
    const scrollTop = grid && keepScroll ? grid.scrollTop : 0;
    // Вкладка «Избранное»: сетка показывает только сохранённые фильмы.
    const favorites = Boolean(state.cinemaFavoritesOpen);
    if (grid) {
      grid.textContent = "";
    }
    const errors = state.cinemaCatalogErrors || {};
    const failedSources = Object.keys(errors);
    if (failedSources.length && !state.cinemaCatalogLoading && !favorites) {
      // Причины сбоев источников пишем в журнал браузера, а не в строку
      // статуса: окно выбора фильма остаётся коротким и спокойным.
      console.warn(
        "кинозал: источники каталога не ответили —",
        failedSources.map((key) => `${key}: ${errors[key]}`).join("; ")
      );
    }
    if (ui.cinemaCatalogStatus) {
      let text = "";
      if (favorites) {
        const total = (state.cinemaFavorites || []).length;
        text = total
          ? t("В избранном") + ": " + total
          : t("В избранном пока пусто");
      } else if (state.cinemaCatalogLoading) {
        if (state.cinemaCatalogNotice) {
          text = t(`Ищу по всем источникам: ${state.cinemaCatalogNotice}`);
        } else {
          text = t(state.cinemaCatalogFeatured ? "Загружаю витрину…" : "Ищу…");
        }
      } else if (state.cinemaCatalogError) {
        text = t(state.cinemaCatalogError);
      } else if (state.cinemaCatalogFeatured) {
        if (!(state.cinemaCatalogItems || []).length) {
          text = t("Ничего не нашлось: попробуйте другие фильтры.");
        } else {
          const shown = state.cinemaCatalogItems.length;
          const total = Number(state.cinemaCatalogFeaturedTotal) || shown;
          // Когда сервер собрал больше карточек, чем показано, видно, сколько
          // всего есть: «Витрина Rutube: 100 из 357».
          text = t(
            total > shown
              ? `Витрина Rutube: ${shown} из ${total}`
              : `Витрина Rutube: ${shown}`
          );
        }
      } else if (!state.cinemaCatalogQuery) {
        text = t("Введите название фильма — поиск идёт по всем источникам.");
      } else if (!(state.cinemaCatalogItems || []).length) {
        text = t("Ничего не нашлось: попробуйте другое название.");
      } else {
        text = t(`Найдено фильмов: ${state.cinemaCatalogItems.length}`);
      }
      ui.cinemaCatalogStatus.textContent = text;
    }
    if (!grid) {
      cinemaCatalogRenderMore();
      return;
    }
    if (favorites) {
      // Вкладка «Избранное»: карточки сохранённых фильмов в порядке
      // добавления, а пустой список объясняет, как фильм сюда попадает.
      const rows = (state.cinemaFavorites || []).slice();
      if (!rows.length) {
        const empty = document.createElement("div");
        empty.className = "cinema-favorites-empty";
        const title = document.createElement("span");
        title.className = "cinema-favorites-empty-title";
        title.textContent = t("Здесь появятся избранные фильмы");
        empty.appendChild(title);
        const hint = document.createElement("span");
        hint.className = "cinema-favorites-empty-hint";
        hint.textContent = t(
          "Нажмите на закладку на карточке фильма или в его подробностях — он останется здесь и после перезапуска."
        );
        empty.appendChild(hint);
        grid.appendChild(empty);
        cinemaCatalogRenderMore();
        return;
      }
      rows.forEach((item) => {
        grid.appendChild(cinemaCatalogCard(item));
      });
      cinemaCatalogRenderMore();
      return;
    }
    cinemaCatalogOrdered(state.cinemaCatalogItems).forEach((item) => {
      const card = cinemaCatalogCard(item);
      if (card) {
        grid.appendChild(card);
      }
    });
    if (keepScroll) {
      grid.scrollTop = scrollTop;
    }
    state.cinemaCatalogKeepScroll = false;
    cinemaCatalogRenderMore();
  }

  // Кнопка «Показать ещё»: видна только в витрине, когда сервер собрал больше
  // карточек, чем уже показано. Пока идёт догрузка следующей сотни — подпись
  // «Загружаю…» и кнопка заблокирована.
  function cinemaCatalogRenderMore() {
    const wrap = ui.cinemaCatalogMore;
    if (!wrap) {
      return;
    }
    const shown = (state.cinemaCatalogItems || []).length;
    const total = Number(state.cinemaCatalogFeaturedTotal) || shown;
    const canMore =
      Boolean(state.cinemaCatalogFeatured) &&
      !state.cinemaFavoritesOpen &&
      !state.cinemaCatalogError &&
      shown > 0 &&
      total > shown &&
      shown < CINEMA_FEATURED_LIMIT_MAX;
    wrap.hidden = !canMore;
    if (ui.cinemaCatalogMoreBtn) {
      ui.cinemaCatalogMoreBtn.disabled = Boolean(state.cinemaCatalogMoreLoading);
      ui.cinemaCatalogMoreBtn.textContent = t(
        state.cinemaCatalogMoreLoading ? "Загружаю…" : "Показать ещё"
      );
    }
    if (ui.cinemaCatalogMoreCount) {
      ui.cinemaCatalogMoreCount.textContent = canMore
        ? t(`Показано ${shown} из ${total}`)
        : "";
    }
  }

  async function cinemaCatalogSearch(options) {
    const opts = options || {};
    const input = ui.cinemaCatalogInput;
    const query = String(
      opts.query !== undefined ? opts.query : input ? input.value : ""
    ).trim();
    // Пустое поле поиска — витрина: популярное и новинки Kodik по фильтрам.
    if (!query) {
      return cinemaCatalogLoadFeatured();
    }
    if (query.length < 2) {
      showToast("Введите название фильма (минимум 2 буквы)");
      if (input) {
        input.focus();
      }
      return [];
    }
    const ticket = (state.cinemaCatalogTicket =
      (state.cinemaCatalogTicket || 0) + 1);
    // Поиск показывает выдачу: вкладка «Избранное» уступает ему место.
    cinemaFavoritesStandDown();
    state.cinemaCatalogQuery = query;
    state.cinemaCatalogFeatured = false;
    state.cinemaCatalogLoading = true;
    state.cinemaCatalogError = "";
    state.cinemaCatalogNotice = String(opts.notice || "");
    cinemaCatalogSyncControls();
    cinemaCatalogRenderModes();
    cinemaCatalogRender();
    try {
      const params = new URLSearchParams({
        q: query,
        source: state.cinemaCatalogSource || "",
        sort: String(state.cinemaCatalogSort || "fresh"),
      });
      // Вид карточки: «Все» — параметр не передаётся.
      if (state.cinemaCatalogKind) {
        params.set("kind", String(state.cinemaCatalogKind));
      }
      // «Без трейлеров (> 40 мин)»: порог длительности считает сервер.
      if (state.cinemaCatalogNoTrailers) {
        params.set("min_duration", "2400");
      }
      const response = await fetch(`/api/cinema/catalog/search?${params.toString()}`);
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
      if (ticket !== state.cinemaCatalogTicket) {
        // Пока шёл поиск, пользователь уже открыл витрину — ответ устарел.
        return state.cinemaCatalogItems;
      }
      // Плейлисты — первыми, остальные карточки в порядке выбранной
      // сортировки (её уже применил сервер).
      state.cinemaCatalogItems = cinemaCatalogOrdered(
        Array.isArray(payload.items) ? payload.items : []
      );
      state.cinemaCatalogErrors =
        payload.errors && typeof payload.errors === "object" ? payload.errors : {};
      state.cinemaCatalogKindCounts =
        payload.kinds && typeof payload.kinds === "object" ? payload.kinds : {};
    } catch (error) {
      if (ticket !== state.cinemaCatalogTicket) {
        return state.cinemaCatalogItems;
      }
      state.cinemaCatalogItems = [];
      state.cinemaCatalogErrors = {};
      state.cinemaCatalogKindCounts = {};
      state.cinemaCatalogError = `Каталог недоступен: ${(error && error.message) || "ошибка"}`;
    }
    state.cinemaCatalogLoading = false;
    state.cinemaCatalogNotice = "";
    if (!state.cinemaCatalogError) {
      cinemaSearchHistoryRemember(query);
    }
    cinemaCatalogSyncControls();
    cinemaCatalogRenderKinds();
    cinemaCatalogRender();
    return state.cinemaCatalogItems;
  }

  // Витрина каталога: популярное и новинки Rutube при пустом поле поиска.
  // Фильтры — режим, десятилетие, жанр и вид; ответ кэширует сервер.
  // Витрина держит 100 карточек: options.more (кнопка «Показать ещё») просит
  // следующую сотню, пока сервер не вернёт все собранные карточки.
  async function cinemaCatalogLoadFeatured(options) {
    const opts = options || {};
    const more = Boolean(opts.more) && Boolean(state.cinemaCatalogFeatured);
    const previous = Number(state.cinemaCatalogFeaturedLimit) || 0;
    const limit = more
      ? Math.min(previous + CINEMA_FEATURED_PAGE, CINEMA_FEATURED_LIMIT_MAX)
      : CINEMA_FEATURED_PAGE;
    const ticket = (state.cinemaCatalogTicket =
      (state.cinemaCatalogTicket || 0) + 1);
    // Витрина показывает полки: вкладка «Избранное» уступает ей место.
    cinemaFavoritesStandDown();
    state.cinemaCatalogQuery = "";
    state.cinemaCatalogFeatured = true;
    state.cinemaCatalogError = "";
    state.cinemaCatalogNotice = "";
    state.cinemaCatalogMoreLoading = more;
    if (more) {
      // Догрузка следующей сотни: сетка уже на экране, статус не мигает
      // «Загружаю витрину…», скролл остаётся на месте.
      state.cinemaCatalogKeepScroll = true;
    } else {
      state.cinemaCatalogFeaturedLimit = limit;
      state.cinemaCatalogFeaturedTotal = 0;
      state.cinemaCatalogLoading = true;
    }
    cinemaCatalogSyncControls();
    cinemaCatalogRenderModes();
    cinemaCatalogRenderKinds();
    cinemaCatalogRender();
    try {
      const params = new URLSearchParams({
        mode: String(state.cinemaCatalogMode || "popular"),
        decade: String(state.cinemaCatalogDecade || ""),
        genre: String(state.cinemaCatalogGenre || ""),
        kind: String(state.cinemaCatalogKind || ""),
        limit: String(limit),
      });
      const response = await fetch(
        `/api/cinema/catalog/featured?${params.toString()}`
      );
      const payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
      if (ticket !== state.cinemaCatalogTicket) {
        // Пока грузилась витрина, пользователь уже начал поиск — ответ устарел.
        return state.cinemaCatalogItems;
      }
      state.cinemaCatalogFeaturedLimit = limit;
      state.cinemaCatalogItems = Array.isArray(payload.items) ? payload.items : [];
      // total — сколько карточек всего собрано по фильтрам: по нему кнопка
      // «Показать ещё» понимает, есть ли что догружать.
      state.cinemaCatalogFeaturedTotal =
        Number(payload.total) || state.cinemaCatalogItems.length;
      state.cinemaCatalogErrors =
        payload.errors && typeof payload.errors === "object" ? payload.errors : {};
    } catch (error) {
      if (ticket !== state.cinemaCatalogTicket) {
        return state.cinemaCatalogItems;
      }
      if (!more) {
        state.cinemaCatalogItems = [];
        state.cinemaCatalogFeaturedTotal = 0;
      }
      state.cinemaCatalogErrors = {};
      state.cinemaCatalogError = `Витрина недоступна: ${(error && error.message) || "ошибка"}`;
    }
    state.cinemaCatalogLoading = false;
    state.cinemaCatalogMoreLoading = false;
    if (more) {
      // Сетка перерисуется с добавленными карточками: держим позицию скролла,
      // чтобы список не прыгал к первой карточке.
      state.cinemaCatalogKeepScroll = true;
    }
    cinemaCatalogRender();
    return state.cinemaCatalogItems;
  }

  // Клик по карточке витрины: открываем сам фильм по его источнику и id —
  // сервер отдаёт варианты (озвучки, сезоны, серии, качества), а поток
  // запускается кнопкой «Включить для всех». Если источник вариантов не дал,
  // cinemaCatalogStart сам уходит в поиск по названию.
  function cinemaCatalogShowcaseOpen(item) {
    return cinemaCatalogStart(item, null, { showcase: true });
  }

  // Лупа на карточке витрины: название подставляется в поле поиска и ищется
  // по всем источникам — там найдутся озвучки, серии и поток.
  function cinemaCatalogShowcasePick(item) {
    const title = cinemaCleanTitle(item && item.title);
    if (!title) {
      return [];
    }
    if (ui.cinemaCatalogInput) {
      ui.cinemaCatalogInput.value = title;
    }
    return cinemaCatalogSearch({ query: title, notice: title });
  }

  // Варианты просмотра: источники отдают плоский список
  // {pick, voice, season, episode, quality, kind}. Интерфейс строит из него
  // зависимые списки: серии — от сезона, качества — от озвучки и серии.
  function cinemaVariantNumbers(rows, field) {
    const seen = [];
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      const value = Number(row && row[field]) || 0;
      if (value > 0 && seen.indexOf(value) < 0) {
        seen.push(value);
      }
    });
    seen.sort((left, right) => left - right);
    return seen;
  }

  function cinemaVariantStrings(rows, field) {
    const seen = [];
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      const value = String((row && row[field]) || "").trim();
      if (value && seen.indexOf(value) < 0) {
        seen.push(value);
      }
    });
    return seen;
  }

  // Подбирает ближайший доступный вариант: выбранные значения сохраняются,
  // если они есть в списке, иначе берётся первый доступный сезон/серия/качество.
  function cinemaVariantResolve(variants, wanted) {
    const rows = Array.isArray(variants) ? variants : [];
    if (!rows.length) {
      return {
        voice: "",
        season: 0,
        episode: 0,
        quality: "",
        pick: "",
        voices: [],
        seasons: [],
        episodes: [],
        qualities: [],
      };
    }
    const want = Object.assign({}, wanted || {});
    if (want.pick) {
      const picked = rows.find(
        (row) => String(row.pick || "") === String(want.pick)
      );
      if (picked) {
        want.voice = picked.voice;
        want.season = picked.season;
        want.episode = picked.episode;
        want.quality = picked.quality;
      }
    }
    const voices = cinemaVariantStrings(rows, "voice");
    let voice = String(want.voice || "").trim();
    if (voice && voices.indexOf(voice) < 0) {
      voice = "";
    }
    if (!voice) {
      voice = voices[0] || "";
    }
    let pool = rows.filter((row) => {
      const value = String(row.voice || "").trim();
      return !voice || value === voice || !value;
    });
    if (!pool.length) {
      pool = rows.slice();
    }
    const allSeasons = cinemaVariantNumbers(pool, "season");
    let season = Number(want.season) || 0;
    if (allSeasons.length) {
      if (allSeasons.indexOf(season) < 0) {
        season = allSeasons[0];
      }
      pool = pool.filter((row) => (Number(row.season) || 0) === season);
    } else {
      season = 0;
    }
    const episodesList = cinemaVariantNumbers(pool, "episode");
    let episode = Number(want.episode) || 0;
    if (episodesList.length) {
      if (episodesList.indexOf(episode) < 0) {
        episode = episodesList[0];
      }
      pool = pool.filter((row) => (Number(row.episode) || 0) === episode);
    } else {
      episode = 0;
    }
    const qualities = cinemaVariantStrings(pool, "quality");
    let quality = String(want.quality || "").trim();
    if (quality && qualities.indexOf(quality) < 0) {
      quality = "";
    }
    if (!quality) {
      quality = qualities[0] || "";
    }
    const row =
      pool.find((entry) => String(entry.quality || "") === quality) ||
      pool[0] ||
      rows[0];
    return {
      voice: String(row.voice || ""),
      season: Number(row.season) || 0,
      episode: Number(row.episode) || 0,
      quality: String(row.quality || ""),
      pick: String(row.pick || ""),
      voices: voices,
      seasons: allSeasons,
      episodes: episodesList,
      qualities: qualities,
    };
  }

  // Есть ли что выбирать: одна озвучка, один сезон и одна серия — не выбор.
  function cinemaVariantChoiceNeeded(variants) {
    const rows = Array.isArray(variants) ? variants : [];
    if (rows.length < 2) {
      return false;
    }
    return (
      cinemaVariantStrings(rows, "voice").length > 1 ||
      cinemaVariantNumbers(rows, "season").length > 1 ||
      cinemaVariantNumbers(rows, "episode").length > 1 ||
      cinemaVariantStrings(rows, "quality").length > 1
    );
  }

  function cinemaFillSelect(select, wrap, values, current, labelOf) {
    if (!select || !wrap) {
      return;
    }
    const rows = Array.isArray(values) ? values : [];
    select.textContent = "";
    rows.forEach((value) => {
      const option = document.createElement("option");
      option.value = String(value);
      option.textContent = String(labelOf ? labelOf(value) : value);
      select.appendChild(option);
    });
    wrap.hidden = rows.length < 2;
    select.value = String(current == null ? "" : current);
  }

  // --- Селекторы текущего фильма над плеером: смена качества/серии --- //
  function cinemaVariantsRender() {
    const box = ui.cinemaVariants;
    if (!box) {
      return;
    }
    const current = state.cinemaCurrent;
    const rows =
      current && Array.isArray(current.variants) ? current.variants : [];
    const visible = Boolean(current) && cinemaVariantChoiceNeeded(rows);
    box.hidden = !visible;
    if (!visible) {
      return;
    }
    const choice = cinemaVariantResolve(rows, current.choice || {});
    current.choice = choice;
    if (ui.cinemaVariantsTitle) {
      ui.cinemaVariantsTitle.textContent = String(current.title || t("Фильм"));
      ui.cinemaVariantsTitle.title = String(current.title || "");
    }
    cinemaFillSelect(
      ui.cinemaVariantsVoice,
      ui.cinemaVariantsVoiceWrap,
      choice.voices,
      choice.voice,
      (value) => String(value || t("Озвучка"))
    );
    cinemaFillSelect(
      ui.cinemaVariantsSeason,
      ui.cinemaVariantsSeasonWrap,
      choice.seasons,
      choice.season,
      (value) => t(`Сезон ${value}`)
    );
    cinemaFillSelect(
      ui.cinemaVariantsEpisode,
      ui.cinemaVariantsEpisodeWrap,
      choice.episodes,
      choice.episode,
      (value) => t(`Серия ${value}`)
    );
    cinemaFillSelect(
      ui.cinemaVariantsQuality,
      ui.cinemaVariantsQualityWrap,
      choice.qualities,
      choice.quality,
      (value) => String(value || t("Качество"))
    );
  }

  async function cinemaVariantsChanged(field, value) {
    const current = state.cinemaCurrent;
    if (!current || !cinemaAvailable()) {
      return false;
    }
    if (!cinemaIsLeader()) {
      showToast("Переключать озвучку и качество может ведущий");
      cinemaVariantsRender();
      return false;
    }
    const next = Object.assign({}, current.choice || {});
    // Пользователь сменил озвучку, сезон, серию или качество — прошлый pick
    // больше не актуален: иначе cinemaVariantResolve вернул бы старый вариант.
    next.pick = "";
    next[field] =
      field === "season" || field === "episode"
        ? Number(value) || 0
        : String(value || "");
    const choice = cinemaVariantResolve(current.variants, next);
    const same = Boolean(current.choice) && choice.pick === current.choice.pick;
    current.choice = choice;
    cinemaVariantsRender();
    if (same) {
      return false;
    }
    const video = ui.cinemaVideo;
    const time = video ? Math.max(0, Number(video.currentTime) || 0) : 0;
    const paused = video ? Boolean(video.paused) : false;
    return cinemaCatalogPlay(
      {
        source: current.source,
        id: current.id,
        title: current.title,
        poster: current.poster || "",
        year: current.year || "",
      },
      choice.pick,
      current.variants,
      { resume: true, time: time, paused: paused }
    );
  }

  // --- Детали выбранного в каталоге фильма (до включения) --- //
  function cinemaDetailsRender() {
    const picked = state.cinemaCatalogPick;
    if (!picked) {
      return;
    }
    const rows = Array.isArray(picked.variants) ? picked.variants : [];
    const choice = cinemaVariantResolve(rows, picked.choice || {});
    picked.choice = choice;
    if (ui.cinemaDetailsTitle) {
      ui.cinemaDetailsTitle.textContent = cinemaCleanTitle(
        (picked.item && picked.item.title) || t("Фильм")
      );
    }
    // Постер, год/жанр/рейтинг и описание: то, что раньше теснилось в карточке.
    const item = picked.item || {};
    const posterUrl = cinemaCatalogPosterUrl(item.poster);
    if (ui.cinemaDetailsPoster) {
      if (posterUrl) {
        ui.cinemaDetailsPoster.src = posterUrl;
        ui.cinemaDetailsPoster.hidden = false;
      } else {
        ui.cinemaDetailsPoster.removeAttribute("src");
        ui.cinemaDetailsPoster.hidden = true;
      }
    }
    if (ui.cinemaDetailsMeta) {
      const meta = [
        item.year,
        item.genre,
        item.rating ? `★ ${item.rating}` : "",
        item.note ? t(String(item.note)) : "",
      ]
        .map((value) => String(value || "").trim())
        .filter(Boolean);
      ui.cinemaDetailsMeta.textContent = meta.join(" · ");
    }
    // Бейдж вида: «Фильм», «Сериал», «Мультфильм» или «Аниме» — сразу видно,
    // что откроется. Класс вида — is-movie/is-serial/is-cartoon/is-anime.
    if (ui.cinemaDetailsKind) {
      const kind = cinemaKindOf(item);
      ui.cinemaDetailsKind.textContent = cinemaKindLabel(item);
      ui.cinemaDetailsKind.className = "cinema-details-kind is-" + kind;
      ui.cinemaDetailsKind.hidden = false;
    }
    // Факты карточки: год, дата публикации, длительность, просмотры и озвучка.
    if (ui.cinemaDetailsFacts) {
      ui.cinemaDetailsFacts.textContent = "";
      const facts = [
        item.year ? String(item.year) : "",
        cinemaHumanDate(item.published_ts),
        cinemaHumanDuration(item.duration),
        cinemaHumanViews(item.views),
        item.voice ? `${t("Озвучка")}: ${String(item.voice)}` : "",
      ].filter(Boolean);
      facts.forEach((value) => {
        const fact = document.createElement("span");
        fact.className = "cinema-fact";
        fact.textContent = value;
        ui.cinemaDetailsFacts.appendChild(fact);
      });
      ui.cinemaDetailsFacts.hidden = !facts.length;
    }
    if (ui.cinemaDetailsOverview) {
      const overview = String(item.overview || "").trim();
      ui.cinemaDetailsOverview.textContent = overview;
      ui.cinemaDetailsOverview.hidden = !overview;
    }
    cinemaFillSelect(
      ui.cinemaDetailsVoice,
      ui.cinemaDetailsVoiceWrap,
      choice.voices,
      choice.voice,
      (value) => String(value || t("Озвучка"))
    );
    cinemaFillSelect(
      ui.cinemaDetailsSeason,
      ui.cinemaDetailsSeasonWrap,
      choice.seasons,
      choice.season,
      (value) => t(`Сезон ${value}`)
    );
    cinemaFillSelect(
      ui.cinemaDetailsEpisode,
      ui.cinemaDetailsEpisodeWrap,
      choice.episodes,
      choice.episode,
      (value) => t(`Серия ${value}`)
    );
    cinemaFillSelect(
      ui.cinemaDetailsQuality,
      ui.cinemaDetailsQualityWrap,
      choice.qualities,
      choice.quality,
      (value) => String(value || t("Качество"))
    );
    cinemaDetailsEpisodesRender(rows, choice);
    if (ui.cinemaDetailsNotice) {
      ui.cinemaDetailsNotice.textContent = String(picked.notice || "");
    }
    // Закладка «В избранное» в шапке деталей: подсвечена у сохранённого фильма.
    cinemaDetailsFavRender();
  }

  // Список серий в деталях: кнопка на серию («Серия 5 · название · 10:14»),
  // текущая серия подсвечена. Клик выбирает серию — как селектор «Серия».
  function cinemaDetailsEpisodesRender(rows, choice) {
    const box = ui.cinemaDetailsEpisodes;
    const list = ui.cinemaDetailsEpisodesList;
    if (!box || !list) {
      return;
    }
    list.textContent = "";
    const season = Number(choice && choice.season) || 0;
    const current = Number(choice && choice.episode) || 0;
    const parts = [];
    const seenEpisodes = {};
    (Array.isArray(rows) ? rows : []).forEach((row) => {
      if (!row || (Number(row.episode) || 0) <= 0) {
        return;
      }
      const rowSeason = Number(row.season) || 0;
      if (season && rowSeason && rowSeason !== season) {
        return;
      }
      // Серия приходит несколькими строками (по одной на качество): в списке
      // серий она показывается один раз — первая строка несёт название.
      const key = `${rowSeason}:${Number(row.episode) || 0}`;
      if (seenEpisodes[key]) {
        return;
      }
      seenEpisodes[key] = true;
      parts.push(row);
    });
    const visible = parts.length > 1;
    box.hidden = !visible;
    if (!visible) {
      return;
    }
    if (ui.cinemaDetailsEpisodesTitle) {
      ui.cinemaDetailsEpisodesTitle.textContent = `${t("Серии")} · ${parts.length}`;
    }
    let active = null;
    parts.forEach((row) => {
      const episode = Number(row.episode) || 0;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "cinema-episode" + (episode === current ? " is-active" : "");
      button.dataset.episode = String(episode);
      button.dataset.season = String(Number(row.season) || 0);
      const number = document.createElement("span");
      number.className = "cinema-episode-number";
      number.textContent = t(`Серия ${episode}`);
      button.appendChild(number);
      const title = String(row.title || "").trim();
      if (title) {
        const label = document.createElement("span");
        label.className = "cinema-episode-title";
        label.textContent = cinemaCleanTitle(title);
        label.title = cinemaCleanTitle(title);
        button.appendChild(label);
      }
      const clock = cinemaEpisodeClock(row.duration);
      if (clock) {
        const duration = document.createElement("span");
        duration.className = "cinema-episode-duration";
        duration.textContent = clock;
        button.appendChild(duration);
      }
      button.addEventListener("click", () => {
        cinemaDetailsPickedEpisode(row.season, episode);
      });
      if (episode === current) {
        active = button;
      }
      list.appendChild(button);
    });
    if (active) {
      // Текущая серия всегда на виду: список длинный, а она может быть ниже.
      list.scrollTop = Math.max(
        0,
        active.offsetTop - list.clientHeight / 2 + active.offsetHeight / 2
      );
    }
  }

  // Клик по серии в списке: выбор серии (и сезона, если он известен).
  function cinemaDetailsPickedEpisode(season, episode) {
    const picked = state.cinemaCatalogPick;
    if (!picked) {
      return;
    }
    const next = Object.assign({}, picked.choice || {});
    next.pick = "";
    if (Number(season) > 0) {
      next.season = Number(season);
    }
    next.episode = Number(episode) || 0;
    picked.choice = cinemaVariantResolve(picked.variants, next);
    cinemaDetailsRender();
  }

  function cinemaDetailsShow(item, variants, notice, wanted) {
    // Детали занимают окно целиком: панель истории и вкладка «Избранное»
    // уступают им место.
    cinemaHistoryShow(false);
    cinemaFavoritesStandDown();
    state.cinemaCatalogPick = {
      item: item,
      variants: Array.isArray(variants) ? variants : [],
      notice: String(notice || ""),
      // Место начала из истории («Продолжить»): карточка передаст его плееру.
      time: Math.max(0, Math.round(Number(wanted && wanted.time) || 0)),
      // wanted приходит из истории просмотров («Продолжить») — озвучка,
      // сезон и серия тогда восстанавливаются как в прошлый раз.
      choice: cinemaVariantResolve(variants, wanted || {}),
      // Фильм открыт из витрины: если поток не отдадут, ищем его по названию.
      showcase: Boolean(wanted && wanted.showcase),
    };
    if (ui.cinemaDetails) {
      ui.cinemaDetails.hidden = false;
    }
    if (ui.cinemaCatalogGrid) {
      ui.cinemaCatalogGrid.hidden = true;
    }
    // Пока открыты детали, поиск, чипы источников и статус окна скрыты:
    // экран занят одним фильмом (правило в styles.css).
    if (ui.cinemaCatalogWindow) {
      ui.cinemaCatalogWindow.classList.add("is-details");
    }
    cinemaDetailsRender();
  }

  function cinemaDetailsHide() {
    state.cinemaCatalogPick = null;
    if (ui.cinemaDetails) {
      ui.cinemaDetails.hidden = true;
    }
    if (ui.cinemaCatalogGrid) {
      ui.cinemaCatalogGrid.hidden = false;
    }
    if (ui.cinemaCatalogWindow) {
      ui.cinemaCatalogWindow.classList.remove("is-details");
    }
  }

  function cinemaDetailsChanged(field, value) {
    const picked = state.cinemaCatalogPick;
    if (!picked) {
      return;
    }
    const next = Object.assign({}, picked.choice || {});
    // Прошлый pick привязан к прежней комбинации озвучки, сезона, серии и
    // качества — сбрасываем его, чтобы новый выбор пользователя применился.
    next.pick = "";
    next[field] =
      field === "season" || field === "episode"
        ? Number(value) || 0
        : String(value || "");
    picked.choice = cinemaVariantResolve(picked.variants, next);
    cinemaDetailsRender();
  }

  async function cinemaDetailsPlay() {
    const picked = state.cinemaCatalogPick;
    if (!picked || !picked.item) {
      return false;
    }
    const choice = cinemaVariantResolve(picked.variants, picked.choice || {});
    picked.choice = choice;
    if (ui.cinemaDetailsPlay) {
      ui.cinemaDetailsPlay.disabled = true;
    }
    const opened = await cinemaCatalogPlay(
      picked.item,
      choice.pick,
      picked.variants,
      { time: Math.max(0, Math.round(Number(picked.time) || 0)) }
    );
    if (ui.cinemaDetailsPlay) {
      ui.cinemaDetailsPlay.disabled = false;
    }
    if (
      !opened &&
      picked.showcase &&
      cinemaAvailable() &&
      !cinemaIsLockedViewer()
    ) {
      // Фильм из витрины не отдал поток: закрываем детали и ищем то же
      // название по всем источникам — там найдутся рабочие озвучки и серии.
      cinemaDetailsHide();
      showToast("Источник не отдал поток — ищу по названию");
      cinemaCatalogShowcasePick(picked.item);
    }
    return opened;
  }

  // Клик по карточке каталога всегда открывает панель деталей фильма:
  // сервер отдаёт варианты (озвучки, сезоны, серии, качества), а поток
  // запускается только кнопкой «Включить для всех». Так случайный клик по
  // выдаче не переключает фильм у всех участников комнаты. options.showcase
  // помечает карточку витрины: если источник вариантов не отдал (у Kodik в
  // витрине только афиша), название уходит в поиск по всем источникам.
  async function cinemaCatalogStart(item, wanted, options) {
    const opts = options || {};
    if (!item || !item.source || !item.id) {
      return false;
    }
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return false;
    }
    if (cinemaIsLockedViewer()) {
      showToast(
        `Фильм включил ${state.cinemaLeaderName || "ведущий"} — смотреть можно, менять нельзя`
      );
      return false;
    }
    let variants = [];
    let notice = "";
    try {
      const params = new URLSearchParams({
        source: String(item.source),
        id: String(item.id),
      });
      const response = await fetch(
        `/api/cinema/catalog/variants?${params.toString()}`
      );
      const payload = await response.json().catch(() => null);
      if (response.ok && payload) {
        variants = Array.isArray(payload.variants) ? payload.variants : [];
        notice = String(payload.notice || "");
      } else if (payload && payload.detail) {
        notice = String(payload.detail);
      }
    } catch (error) {
      variants = [];
    }
    if (opts.showcase && !variants.length && cinemaCleanTitle(item.title)) {
      // Витрина: источник не отдал ни одного варианта — ищем то же название
      // по всем источникам, не открывая пустые детали.
      showToast("Источник не отдал этот фильм — ищу по названию");
      cinemaCatalogShowcasePick(item);
      return true;
    }
    // Карточка всегда открывает детали: фильм включается только кнопкой
    // «Включить для всех», даже если вариантов всего один.
    const wantedNext = Object.assign({}, wanted || {}, {
      showcase: Boolean(opts.showcase),
    });
    cinemaDetailsShow(item, variants, notice, wantedNext);
    return true;
  }

  // Запуск фильма каталога (или смена варианта уже включённого фильма).
  async function cinemaCatalogPlay(item, pick, variants, options) {
    const opts = options || {};
    const resume = Boolean(opts.resume);
    if (!item || !item.source || !item.id) {
      return false;
    }
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return false;
    }
    if (cinemaIsLockedViewer()) {
      showToast(
        `Фильм включил ${state.cinemaLeaderName || "ведущий"} — смотреть можно, менять нельзя`
      );
      return false;
    }
    if (!resume) {
      setCinemaStatus(t(`Готовлю поток: «${item.title || "Фильм"}»…`));
    }
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = false;
    }
    // Место начала: «Продолжить» передаёт сохранённую секунду. Первые секунды
    // и самый конец фильма перематывать смысла нет — начинаем с нуля.
    let startAt = Math.max(0, Math.round(Number(opts.time) || 0));
    if (startAt > 0 && startAt < CINEMA_RESUME_MIN) {
      startAt = 0;
    }
    const totalDuration = Math.max(0, Math.round(Number(item.duration) || 0));
    if (startAt > 0 && totalDuration > 0 && startAt > totalDuration - CINEMA_RESUME_MIN) {
      startAt = 0;
    }
    // Качество берём из выбранной строки вариантов: сервер отдаст поток именно
    // этого разрешения (для «Авто» и пустого выбора — мастер-плейлист).
    const rows = Array.isArray(variants) ? variants : [];
    const chosen =
      rows.find((row) => String((row && row.pick) || "") === String(pick || "")) ||
      null;
    const quality = chosen ? String(chosen.quality || "") : "";
    let payload = null;
    try {
      const response = await fetch("/api/cinema/catalog/play", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source: item.source,
          id: item.id,
          pick: String(pick || ""),
          quality,
          title: item.title || "",
        }),
      });
      payload = await response.json().catch(() => null);
      if (!response.ok || !payload) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
    } catch (error) {
      if (ui.cinemaWaiting) {
        ui.cinemaWaiting.hidden = true;
      }
      if (!resume) {
        setCinemaStatus("");
      }
      showToast(`Не удалось включить фильм: ${(error && error.message) || "ошибка"}`);
      return false;
    }
    if (!payload.url) {
      if (ui.cinemaWaiting) {
        ui.cinemaWaiting.hidden = true;
      }
      if (!resume) {
        setCinemaStatus("");
      }
      showToast("Источник не отдал ссылку на поток");
      return false;
    }
    const source = {
      kind: payload.kind || "video",
      provider: "internet",
      url: String(payload.url),
      link: String(item.link || payload.url),
      ctx: String(payload.ctx || ""),
      title: String(payload.title || item.title || "Фильм"),
      resolved: true,
      // Длительность каталога: полоса прогресса у зрителя до первых метаданных.
      duration: totalDuration,
    };
    // Фильм выбран — окно каталога закрывается, и мы возвращаемся в кинозал.
    state.cinemaCatalogOpen = false;
    cinemaCatalogSync();
    cinemaDetailsHide();
    const opened = await loadCinemaSource(source, {
      source: source,
      time: startAt,
      paused: Boolean(opts.paused),
    });
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = true;
    }
    if (opened) {
      const choice = cinemaVariantResolve(rows, { pick: String(pick || "") });
      cinemaWatchHistoryRemember(item, choice, {
        time: startAt,
        duration: totalDuration || Number(source.duration) || 0,
      });
      state.cinemaCurrent = {
        source: String(item.source),
        id: String(item.id),
        title: String(source.title),
        poster: String(item.poster || ""),
        kind: String(item.kind || ""),
        link: String(item.link || ""),
        year: String(item.year || ""),
        variants: rows,
        choice,
      };
      cinemaVariantsRender();
      if (!resume) {
        showToast(`Фильм включён: «${source.title}»`);
      }
    }
    return opened;
  }

  // Следующая серия текущего сериала: та же озвучка, ближайший номер выше
  // текущего (сначала следующая серия, затем следующий сезон). У фильма и у
  // последней серии ответ пустой — показ просто закрывается.
  function cinemaNextEpisodeChoice() {
    const current = state.cinemaCurrent;
    const rows =
      current && Array.isArray(current.variants) ? current.variants : [];
    if (!rows.length) {
      return null;
    }
    const choice = current.choice || cinemaVariantResolve(rows, {});
    const season = Number(choice.season) || 0;
    const episode = Number(choice.episode) || 0;
    if (episode <= 0) {
      return null;
    }
    const voice = String(choice.voice || "");
    const next = rows
      .filter((row) => {
        const rowSeason = Number(row.season) || 0;
        const rowEpisode = Number(row.episode) || 0;
        if (rowEpisode <= 0) {
          return false;
        }
        if (String(row.voice || "") !== voice) {
          return false;
        }
        return (
          rowSeason > season || (rowSeason === season && rowEpisode > episode)
        );
      })
      .sort(
        (left, right) =>
          (Number(left.season) || 0) - (Number(right.season) || 0) ||
          (Number(left.episode) || 0) - (Number(right.episode) || 0)
      )[0];
    if (!next) {
      return null;
    }
    const resolved = cinemaVariantResolve(rows, {
      voice: voice,
      season: Number(next.season) || 0,
      episode: Number(next.episode) || 0,
    });
    return resolved && resolved.pick ? resolved : null;
  }

  // Автопереход на следующую серию: ведущий включает её для всех (зрители
  // получат новый поток сообщением cinema_load), автономный кинозал — локально.
  async function cinemaPlayNextEpisode(choice) {
    const current = state.cinemaCurrent;
    if (!current || !choice || !choice.pick) {
      return false;
    }
    const item = {
      source: current.source,
      id: current.id,
      title: current.title,
      poster: current.poster || "",
      year: current.year || "",
      kind: current.kind || "",
      link: current.link || "",
    };
    const opened = await cinemaCatalogPlay(
      item,
      choice.pick,
      current.variants,
      { resume: true, time: 0, paused: false }
    );
    if (opened) {
      flashCinema(`▶ ${t(`Смотрю серию ${Number(choice.episode) || 0}`)}`);
    }
    return opened;
  }

  async function cinemaCatalogOpen() {
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return false;
    }
    if (cinemaIsLockedViewer() || (!roomHost() && !state.cinemaSolo)) {
      showToast(
        `Фильм включил ${state.cinemaLeaderName || "ведущий"} — смотреть можно, менять нельзя`
      );
      return false;
    }
    state.cinemaCatalogOpen = true;
    cinemaCatalogSync();
    cinemaDetailsHide();
    cinemaHistoryShow(false);
    cinemaFavoritesStandDown();
    // Окно открывается с начала выдачи: на телефоне старая прокрутка сетки
    // иначе оставляла бы пользователя посреди прошлого списка.
    if (ui.cinemaCatalogGrid) {
      ui.cinemaCatalogGrid.scrollTop = 0;
    }
    if (!(state.cinemaCatalogSources || []).length) {
      await cinemaCatalogLoadSources();
    }
    // Избранное: сначала копия из localStorage, затем список с сервера.
    cinemaFavoritesLoad();
    cinemaFavoritesRender();
    cinemaFavoritesSync();
    cinemaCatalogSyncControls();
    cinemaCatalogRenderChips();
    cinemaCatalogRenderModes();
    cinemaCatalogRenderKinds();
    cinemaCatalogRender();
    cinemaResumeRender();
    cinemaVariantsRender();
    if (ui.cinemaCatalogInput) {
      ui.cinemaCatalogInput.focus();
    }
    // Пустое поле поиска — показываем витрину: популярное и новинки Kodik.
    const typed = String(
      ui.cinemaCatalogInput ? ui.cinemaCatalogInput.value : ""
    ).trim();
    if (!typed && !state.cinemaCatalogQuery) {
      await cinemaCatalogLoadFeatured();
    }
    return true;
  }

  function cinemaCatalogClose() {
    state.cinemaCatalogOpen = false;
    cinemaDetailsHide();
    cinemaHistoryShow(false);
    cinemaFavoritesStandDown();
    cinemaCatalogSync();
    return true;
  }

  function cinemaCatalogToggle() {
    if (state.cinemaCatalogOpen) {
      return Promise.resolve(cinemaCatalogClose());
    }
    return cinemaCatalogOpen();
  }

  async function loadCinemaFromInput() {
    if (!cinemaAvailable()) {
      showToast("Кинозал доступен внутри звонка");
      return;
    }
    if (cinemaIsLockedViewer()) {
      showToast(
        `Фильм включил ${state.cinemaLeaderName || "ведущий"} — смотреть можно, менять нельзя`
      );
      return;
    }
    const raw = ui.cinemaUrlInput ? ui.cinemaUrlInput.value.trim() : "";
    if (!raw) {
      showToast("Вставьте ссылку на видео");
      if (ui.cinemaUrlInput) {
        ui.cinemaUrlInput.focus();
      }
      return;
    }
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = false;
    }
    const opened = await loadCinemaSource(raw, {});
    if (ui.cinemaWaiting) {
      ui.cinemaWaiting.hidden = true;
    }
    if (opened) {
      showToast(
        state.cinemaSolo
          ? "Фильм включён"
          : "Фильм включён для всех участников комнаты"
      );
    }
  }

  function setupCinema() {
    // История каталога переживает перезагрузку страницы.
    state.cinemaSearchHistory = cinemaHistoryLoad(
      CINEMA_SEARCH_HISTORY_KEY,
      CINEMA_HISTORY_LIMIT
    );
    state.cinemaWatchHistory = cinemaHistoryLoad(
      CINEMA_WATCH_HISTORY_KEY,
      CINEMA_HISTORY_LIMIT
    );
    // Кнопка «Продолжить» показывает последний просмотр и место в нём.
    cinemaResumeRender();
    if (ui.cinemaToggleBtn) {
      ui.cinemaToggleBtn.addEventListener("click", toggleCinema);
    }
    if (ui.cinemaCloseBtn) {
      ui.cinemaCloseBtn.addEventListener("click", closeCinema);
    }
    if (ui.cinemaSoloRoomBtn) {
      ui.cinemaSoloRoomBtn.addEventListener("click", () => startCall({ mode: "host" }));
    }
    if (ui.cinemaLoadBtn) {
      ui.cinemaLoadBtn.addEventListener("click", loadCinemaFromInput);
    }
    if (ui.cinemaUrlInput) {
      ui.cinemaUrlInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          loadCinemaFromInput();
        }
      });
    }
    if (ui.cinemaFileBtn) {
      ui.cinemaFileBtn.addEventListener("click", pickCinemaFile);
    }
    if (ui.cinemaFileInput) {
      ui.cinemaFileInput.addEventListener("change", async () => {
        const file = ui.cinemaFileInput.files && ui.cinemaFileInput.files[0];
        ui.cinemaFileInput.value = "";
        if (file) {
          await uploadCinemaFile(file);
        }
      });
    }
    if (ui.cinemaCatalogBtn) {
      ui.cinemaCatalogBtn.addEventListener("click", cinemaCatalogToggle);
    }
    if (ui.cinemaCatalogSearchBtn) {
      ui.cinemaCatalogSearchBtn.addEventListener("click", () => cinemaCatalogSearch());
    }
    if (ui.cinemaHistoryBtn) {
      ui.cinemaHistoryBtn.addEventListener("click", () => {
        cinemaHistoryToggle();
      });
    }
    if (ui.cinemaResumeBtn) {
      ui.cinemaResumeBtn.addEventListener("click", () => {
        cinemaResumePlay();
      });
    }
    if (ui.cinemaSearchHistoryClearBtn) {
      ui.cinemaSearchHistoryClearBtn.addEventListener(
        "click",
        cinemaSearchHistoryClear
      );
    }
    if (ui.cinemaWatchHistoryClearBtn) {
      ui.cinemaWatchHistoryClearBtn.addEventListener(
        "click",
        cinemaWatchHistoryClear
      );
    }
    if (ui.cinemaCatalogCloseBtn) {
      ui.cinemaCatalogCloseBtn.addEventListener("click", cinemaCatalogClose);
    }
    // Чип «Избранное»: вкладка с сохранёнными фильмами в окне каталога.
    if (ui.cinemaCatalogFavoriteChip) {
      ui.cinemaCatalogFavoriteChip.addEventListener("click", () => {
        cinemaFavoritesToggle();
      });
    }
    // Закладка в шапке деталей фильма.
    if (ui.cinemaDetailsFav) {
      ui.cinemaDetailsFav.addEventListener("click", () => {
        const picked = state.cinemaCatalogPick;
        if (picked && picked.item) {
          cinemaFavoriteToggle(picked.item);
        }
      });
    }
    if (ui.cinemaCatalog) {
      // Клик по затемнённому фону тоже закрывает окно выбора фильма.
      ui.cinemaCatalog.addEventListener("click", (event) => {
        if (event.target === ui.cinemaCatalog) {
          cinemaCatalogClose();
        }
      });
    }
    if (ui.cinemaCatalogInput) {
      ui.cinemaCatalogInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          cinemaCatalogSearch();
        }
      });
      // Очистили поле поиска — возвращаемся к витрине.
      ui.cinemaCatalogInput.addEventListener("input", () => {
        const typed = String(ui.cinemaCatalogInput.value || "").trim();
        if (!typed && state.cinemaCatalogQuery) {
          cinemaCatalogLoadFeatured();
        }
      });
    }
    // Витрина: десятилетие и жанр — выбор в списках, запрос сразу новый.
    if (ui.cinemaCatalogYear) {
      ui.cinemaCatalogYear.addEventListener("change", () => {
        state.cinemaCatalogDecade = String(ui.cinemaCatalogYear.value || "");
        cinemaCatalogSyncControls();
        if (state.cinemaCatalogFeatured) {
          cinemaCatalogLoadFeatured();
        }
      });
    }
    if (ui.cinemaCatalogGenre) {
      ui.cinemaCatalogGenre.addEventListener("change", () => {
        state.cinemaCatalogGenre = String(ui.cinemaCatalogGenre.value || "");
        cinemaCatalogSyncControls();
        if (state.cinemaCatalogFeatured) {
          cinemaCatalogLoadFeatured();
        }
      });
    }
    // «Показать ещё»: следующая сотня витрины (100 → 200 → 300 → все).
    if (ui.cinemaCatalogMoreBtn) {
      ui.cinemaCatalogMoreBtn.addEventListener("click", () => {
        if (state.cinemaCatalogMoreLoading) {
          return;
        }
        cinemaCatalogLoadFeatured({ more: true });
      });
    }
    // Сортировка выдачи: выбранный порядок запоминается в state и уходит
    // на сервер, а уже найденное сразу пересортировывается новым запросом.
    if (ui.cinemaCatalogSort) {
      ui.cinemaCatalogSort.addEventListener("change", () => {
        state.cinemaCatalogSort = String(ui.cinemaCatalogSort.value || "fresh");
        cinemaCatalogSyncControls();
        if (state.cinemaCatalogQuery) {
          cinemaCatalogSearch();
        }
      });
    }
    // Фильтр «Без трейлеров (> 40 мин)»: порог длительности проверяет сервер.
    if (ui.cinemaCatalogNoTrailers) {
      ui.cinemaCatalogNoTrailers.addEventListener("click", () => {
        state.cinemaCatalogNoTrailers = !state.cinemaCatalogNoTrailers;
        cinemaCatalogSyncControls();
        if (state.cinemaCatalogQuery) {
          cinemaCatalogSearch();
        }
      });
    }
    if (ui.cinemaDetailsBack) {
      ui.cinemaDetailsBack.addEventListener("click", () => {
        cinemaDetailsHide();
      });
    }
    if (ui.cinemaDetailsPlay) {
      ui.cinemaDetailsPlay.addEventListener("click", () => {
        cinemaDetailsPlay();
      });
    }
    [
      [ui.cinemaDetailsVoice, "voice"],
      [ui.cinemaDetailsSeason, "season"],
      [ui.cinemaDetailsEpisode, "episode"],
      [ui.cinemaDetailsQuality, "quality"],
    ].forEach((pair) => {
      const select = pair[0];
      const field = pair[1];
      if (select) {
        select.addEventListener("change", () => {
          cinemaDetailsChanged(field, select.value);
        });
      }
    });
    [
      [ui.cinemaVariantsVoice, "voice"],
      [ui.cinemaVariantsSeason, "season"],
      [ui.cinemaVariantsEpisode, "episode"],
      [ui.cinemaVariantsQuality, "quality"],
    ].forEach((pair) => {
      const select = pair[0];
      const field = pair[1];
      if (select) {
        select.addEventListener("change", () => {
          cinemaVariantsChanged(field, select.value);
        });
      }
    });
    if (ui.cinemaAudioSelect) {
      ui.cinemaAudioSelect.addEventListener("change", () => {
        if (!cinemaSelectAudio(ui.cinemaAudioSelect.value)) {
          renderCinemaTracks();
        }
      });
    }
    if (ui.cinemaSubtitlesSelect) {
      ui.cinemaSubtitlesSelect.addEventListener("change", () => {
        cinemaSelectSubtitles(ui.cinemaSubtitlesSelect.value);
      });
    }
    if (ui.cinemaPipBtn) {
      ui.cinemaPipBtn.addEventListener("click", () => {
        toggleCinemaPip();
      });
    }
    if (ui.cinemaVideoExpand) {
      // Разворот самого видео — как кнопка «на весь экран» в обычном плеере.
      ui.cinemaVideoExpand.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        toggleCinemaFullscreen();
      });
    }
    if (ui.cinemaStopBtn) {
      ui.cinemaStopBtn.addEventListener("click", () => {
        finishCinemaViewing();
      });
    }
    if (ui.cinemaVolume) {
      let stored = 1;
      try {
        const raw = window.localStorage.getItem("garnyds.cinema.volume");
        if (raw !== null && raw !== "") {
          stored = Number(raw);
        }
      } catch (error) {
        stored = 1;
      }
      state.cinemaVolume = Math.max(0, Math.min(1, Number.isFinite(stored) ? stored : 1));
      ui.cinemaVolume.value = String(state.cinemaVolume);
      if (ui.cinemaVideo) {
        cinemaApplyVolume();
      }
      ui.cinemaVolume.addEventListener("input", () => {
        state.cinemaVolume = Math.max(
          0,
          Math.min(1, Number(ui.cinemaVolume.value) || 0)
        );
        if (ui.cinemaVideo) {
          ui.cinemaVideo.muted = false;
          cinemaApplyVolume();
        }
        try {
          window.localStorage.setItem(
            "garnyds.cinema.volume",
            String(state.cinemaVolume)
          );
        } catch (error) {
          /* приватный режим браузера может запрещать localStorage */
        }
      });
    }
    if (ui.cinemaSoundBtn) {
      ui.cinemaSoundBtn.addEventListener("click", (event) => {
        event.preventDefault();
        event.stopPropagation();
        cinemaEnableSound();
      });
    }
    // Клик мимо кнопки тоже включает звук: в приложении (WebView2) разрешение
    // на звук действует только сразу после действия пользователя.
    watchCinemaSoundGesture();
    if (ui.cinemaSeek) {
      ui.cinemaSeek.addEventListener("input", () => {
        if (!ui.cinemaTime) {
          return;
        }
        const value = Math.max(0, Number(ui.cinemaSeek.value) || 0);
        const total = Math.max(0, Number(state.cinemaTranscode.duration) || 0);
        ui.cinemaTime.textContent =
          total > 0 ? `${cinemaTime(value)} / ${cinemaTime(total)}` : cinemaTime(value);
      });
      ui.cinemaSeek.addEventListener("change", () => {
        const target = Math.max(0, Number(ui.cinemaSeek.value) || 0);
        if (cinemaIsLockedViewer()) {
          showToast(`Перематывает ${state.cinemaLeaderName || "ведущий"}`);
          updateCinemaSeekUi();
          return;
        }
        restartCinemaTranscode(
          target,
          Boolean(state.cinemaClock && state.cinemaClock.playing)
        );
        // Новая секунда запуска — это и есть перемотка: сообщаем всем.
        state.cinemaApplyUntil = 0;
        broadcastCinemaAction("seek");
        flashCinema(`Вы перемотали на ${cinemaTime(target)}`);
      });
    }
    // Окно закрывают: поток ffmpeg не должен остаться висеть без зрителя.
    // Уход страницы в bfcache/фон (окно перекрыли другим приложением) — не
    // закрытие: трансляция обязана продолжаться.
    window.addEventListener("pagehide", (event) => {
      if (event && event.persisted) {
        return;
      }
      if (cinemaTranscodeActive()) {
        stopCinemaTranscode(true);
      }
    });
    // Окно снова в фокусе: фильм должен идти дальше сам, без перезапуска.
    window.addEventListener("focus", () => {
      cinemaResumeAfterFocus();
    });
    // Размер окна изменился — пересчитываем подгонку кадра в полном экране.
    window.addEventListener("resize", () => {
      cinemaFitFullscreenFrame();
    });
    updateCinemaRoleUi();
    const video = ui.cinemaVideo;
    if (video) {
      video.addEventListener("play", () => {
        broadcastCinemaAction("play");
        cinemaSyncMediaState();
      });
      video.addEventListener("pause", () => {
        // Пауза от самого браузера в фоне (окно перекрыли, вкладка скрыта) —
        // это не команда участникам: иначе фильм встал бы у всех.
        if (document.hidden) {
          cinemaWatchProgressStore(false);
          return;
        }
        broadcastCinemaAction("pause");
        cinemaSyncMediaState();
        // Пауза — естественная точка, чтобы запомнить место просмотра.
        cinemaWatchProgressStore(false);
      });
      // Место просмотра для кнопки «Продолжить»: пишем не чаще раза в 5 с,
      // чтобы долгий фильм не дёргал localStorage на каждом обновлении кадра.
      video.addEventListener("timeupdate", () => {
        const now = Date.now();
        if (now - state.cinemaProgressAt < CINEMA_PROGRESS_EVERY) {
          return;
        }
        state.cinemaProgressAt = now;
        cinemaWatchProgressStore(false);
      });
      // Первые кадры пошли — сторож буферизации больше не нужен.
      ["playing", "canplay", "loadeddata"].forEach((name) => {
        video.addEventListener(name, stopCinemaBufferWatch);
      });
      video.addEventListener("seeked", () => {
        // У потока ffmpeg перезагрузка источника тоже даёт seeked: перемотку
        // в этом режиме отправляет сам ползунок (см. выше).
        if (!cinemaTranscodeActive()) {
          broadcastCinemaAction("seek");
        }
      });
      video.addEventListener("volumechange", () => {
        // Наше собственное применение громкости (в том числе приглушение под
        // голос собеседника) не должно переписывать желаемую громкость зрителя.
        if (Math.abs(Number(video.volume) - cinemaExpectedVolume()) < 0.02) {
          if (!video.muted && video.volume > 0 && state.cinemaSoundBlocked) {
            state.cinemaSoundBlocked = false;
            syncCinemaSoundUi();
          }
          return;
        }
        // Временное заглушение автозапуском не должно обнулять громкость:
        // иначе после «Включить звук» фильм остался бы еле слышным.
        if (!video.muted && video.volume > 0) {
          state.cinemaVolume = video.volume;
          if (state.cinemaSoundBlocked) {
            state.cinemaSoundBlocked = false;
            syncCinemaSoundUi();
          }
          if (ui.cinemaVolume) {
            ui.cinemaVolume.value = String(video.volume);
          }
          return;
        }
        if (ui.cinemaVolume) {
          ui.cinemaVolume.value = String(cinemaSoundLevel());
        }
      });
      video.addEventListener("loadedmetadata", () => cinemaFitFullscreenFrame());
      video.addEventListener("resize", () => cinemaFitFullscreenFrame());
      video.addEventListener("dblclick", () => toggleCinemaFullscreen());
      // Мини-окно: состояние кнопки меняется и при закрытии окна системой
      // (крестик на плавающем окне), не только по клику.
      video.addEventListener("enterpictureinpicture", () => syncCinemaPipUi());
      video.addEventListener("leavepictureinpicture", () => syncCinemaPipUi());
      video.addEventListener("loadedmetadata", () => syncCinemaPipUi());
      video.addEventListener("emptied", () => syncCinemaPipUi());
      video.addEventListener("error", () => {
        if (!state.cinemaSource.url) {
          return;
        }
        setCinemaStatus(cinemaErrorText(video));
        clientLog(`кинозал: ошибка воспроизведения (${describeCinemaVideo(video)})`);
      });
      // Долгая пауза в загрузке — обычно недоступный источник или петля NAT:
      // строка в журнале сразу показывает адрес потока и состояние сети.
      video.addEventListener("stalled", () => {
        clientLog(`кинозал: поток не идёт (${describeCinemaVideo(video)})`);
      });
      // Фильм закончился: у сериала включаем следующую серию (её же получают
      // зрители — ведущий рассылает новый поток), у фильма закрываем показ.
      video.addEventListener("ended", () => {
        if (!cinemaAvailable() || !state.cinemaSource.url) {
          return;
        }
        const next = cinemaNextEpisodeChoice();
        if (next && (cinemaIsLeader() || state.cinemaSolo || !state.inCall)) {
          cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
          stopCinemaTranscode(false);
          cinemaPlayNextEpisode(next);
          return;
        }
        if (next) {
          // Зритель: серию переключит ведущий, свой поток не закрываем.
          return;
        }
        if (!cinemaIsLeader() && !state.cinemaSolo && state.inCall) {
          // Зритель ждёт ведущего: он либо включит новую серию, либо остановит.
          setCinemaStatus("Фильм закончился. Ждём ведущего…");
          return;
        }
        cinemaMarkRemoteApply(CINEMA_APPLY_WINDOW);
        stopCinemaTranscode(false);
        finishCinemaViewing();
      });
    }
    // Элемент кинозала (панель, контейнер плеера или само видео) в полном экране.
    const cinemaFullscreenElement = (element) => {
      const panel = ui.cinemaPanel;
      const stage = ui.cinemaStage;
      const video = ui.cinemaVideo;
      if (!element) {
        return false;
      }
      return Boolean(
        (panel && (element === panel || panel.contains(element))) ||
          element === stage ||
          element === video
      );
    };
    document.addEventListener("fullscreenchange", () => {
      const element =
        document.fullscreenElement ||
        document.webkitFullscreenElement ||
        null;
      if (desktopFullscreenApi()) {
        // Десктоп: полный экран элемента плеера внутри WebView2 — переводим в
        // полный экран окно Windows (поверх панели задач), а при выходе
        // (Esc или повторное нажатие) возвращаем окно.
        if (element) {
          if (cinemaFullscreenElement(element)) {
            state.cinemaFullscreen = true;
            updateCinemaFullscreenButton();
          }
          desktopSetFullscreen(true);
        } else {
          state.cinemaFullscreen = false;
          updateCinemaFullscreenButton();
          desktopSetFullscreen(false);
        }
        return;
      }
      if (element) {
        // Браузер развернул элемент кинозала (в том числе родной кнопкой
        // плеера) — режим тот же: чёрная подложка и подгонка кадра.
        if (cinemaFullscreenElement(element) && !state.cinemaFullscreen) {
          state.cinemaFullscreen = true;
          updateCinemaFullscreenButton();
        }
        return;
      }
      if (!state.cinemaFullscreen) {
        return;
      }
      state.cinemaFullscreen = false;
      updateCinemaFullscreenButton();
    });
  }

  // ------------------------------ Чат и файлы ------------------------------- //
  const CHAT_TEXT_LIMIT = 2000;
  const SVG_NS = "http://www.w3.org/2000/svg";

  function desktopApi() {
    return (window.pywebview && window.pywebview.api) || null;
  }

  function chatTimestamp(ts) {
    const date = ts ? new Date(ts) : new Date();
    return date.toLocaleTimeString("ru-RU", {
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function setChatStatus(text) {
    if (ui.chatStatus) {
      ui.chatStatus.textContent = text || "";
    }
  }

  function iconNode(href) {
    const icon = document.createElementNS(SVG_NS, "svg");
    icon.setAttribute("class", "icon");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", href);
    icon.appendChild(use);
    return icon;
  }

  // --------------------- Прогресс передачи файлов в чате -------------------- //
  // Карточка файла показывает реальный прогресс: сколько байт уже прошло из
  // известного размера. Реестр живёт по fileId (скачивание) и по имени — до
  // получения fileId (отправка), чтобы полоса обновлялась сразу.
  const chatFileTransfers = new Map();

  function chatFileKey(file) {
    if (!file) {
      return "";
    }
    const id = String(file.fileId || "").trim();
    if (id) {
      return "id:" + id;
    }
    const name = String(file.name || "").trim();
    const size = Number(file.size) || 0;
    return name ? "name:" + name + ":" + size : "";
  }

  function registerChatFileProgress(file, info) {
    const key = chatFileKey(file);
    if (!key) {
      return null;
    }
    // Карточка после отправки приходит уже с fileId: если прогресс рисовался
    // по имени файла, переиспользуем его — полоса не обнуляется.
    const legacyName = String((info && info.name) || file.name || "").trim();
    const legacySize = Number((info && info.size) || file.size) || 0;
    const legacyKey = legacyName ? "name:" + legacyName + ":" + legacySize : "";
    if (legacyKey && legacyKey !== key) {
      const legacy = chatFileTransfers.get(legacyKey);
      if (legacy) {
        chatFileTransfers.delete(legacyKey);
        chatFileTransfers.set(key, legacy);
        return legacy.box;
      }
    }
    const box = document.createElement("div");
    box.className = "chat-file-progress";
    box.hidden = true;
    const track = document.createElement("div");
    track.className = "chat-file-progress-track";
    const fill = document.createElement("i");
    track.appendChild(fill);
    const line = document.createElement("div");
    line.className = "chat-file-progress-line";
    const text = document.createElement("span");
    text.className = "chat-file-progress-text";
    // Кнопка «Отменить»: видна, только пока скачивание чужого файла можно
    // прервать (браузер и настольное приложение).
    const cancelBtn = document.createElement("button");
    cancelBtn.type = "button";
    cancelBtn.className = "chat-file-cancel";
    cancelBtn.textContent = "Отменить";
    cancelBtn.title = "Остановить скачивание";
    cancelBtn.hidden = true;
    line.appendChild(text);
    line.appendChild(cancelBtn);
    box.appendChild(track);
    box.appendChild(line);
    const entry = {
      name: (info && info.name) || "",
      size: Number((info && info.size) || 0) || 0,
      box: box,
      fill: fill,
      text: text,
      cancelBtn: cancelBtn,
      cancel: null,
    };
    cancelBtn.addEventListener("click", () => {
      const stop = entry.cancel;
      entry.cancel = null;
      entry.cancelBtn.hidden = true;
      if (typeof stop === "function") {
        stop();
      }
    });
    chatFileTransfers.set(key, entry);
    return box;
  }

  function updateChatFileProgress(file, done, total, stage) {
    const key = typeof file === "string" ? file : chatFileKey(file);
    const entry = key ? chatFileTransfers.get(key) : null;
    if (!entry) {
      return;
    }
    const size = Number(total) || entry.size || 0;
    const passed = Math.max(0, Number(done) || 0);
    const percent = size ? Math.min(100, Math.floor((passed / size) * 100)) : 0;
    // Размер неизвестен (сервер не прислал Content-Length): полоса пульсирует
    // на всю ширину, а подпись показывает уже пройденные байты.
    const running = stage !== "done" && stage !== "error" && stage !== "cancelled";
    entry.box.hidden = false;
    entry.box.classList.toggle("is-indeterminate", !size && running);
    entry.fill.style.width = size
      ? percent + "%"
      : stage === "done"
        ? "100%"
        : "0%";
    if (stage === "done") {
      entry.box.classList.add("is-done");
      entry.box.classList.remove("is-error");
      entry.text.textContent = size ? humanSize(size) + " — передано" : "Передано";
      clearChatFileCancel(key);
      return;
    }
    if (stage === "error") {
      entry.box.classList.add("is-error");
      entry.box.classList.remove("is-done");
      entry.text.textContent = "Передача прервана";
      clearChatFileCancel(key);
      return;
    }
    if (stage === "cancelled") {
      entry.box.classList.add("is-error");
      entry.box.classList.remove("is-done");
      entry.text.textContent = "Скачивание отменено";
      clearChatFileCancel(key);
      return;
    }
    entry.box.classList.remove("is-done", "is-error");
    entry.text.textContent = size
      ? humanSize(passed) + " / " + humanSize(size) + " (" + percent + "%)"
      : humanSize(passed) + " передано";
  }

  function clearChatFileProgress(file) {
    const key = typeof file === "string" ? file : chatFileKey(file);
    if (key) {
      chatFileTransfers.delete(key);
    }
  }

  // Кнопка «Отменить» в карточке: функцию отмены даёт сама загрузка
  // (AbortController в браузере или мост настольного приложения).
  function setChatFileCancel(file, stop) {
    const key = typeof file === "string" ? file : chatFileKey(file);
    const entry = key ? chatFileTransfers.get(key) : null;
    if (!entry) {
      return false;
    }
    entry.cancel = typeof stop === "function" ? stop : null;
    entry.cancelBtn.hidden = !entry.cancel;
    return Boolean(entry.cancel);
  }

  function clearChatFileCancel(file) {
    const key = typeof file === "string" ? file : chatFileKey(file);
    const entry = key ? chatFileTransfers.get(key) : null;
    if (!entry) {
      return;
    }
    entry.cancel = null;
    entry.cancelBtn.hidden = true;
  }

  function buildChatFileElement(file, own) {
    const wrap = document.createElement("div");
    wrap.className = "chat-file";
    wrap.appendChild(iconNode("#i-files"));

    const info = document.createElement("div");
    info.className = "chat-file-info";
    const name = document.createElement("span");
    name.className = "chat-file-name";
    name.textContent = file.name || "файл";
    name.title = file.name || "файл";
    const size = document.createElement("span");
    size.className = "chat-file-size";
    size.textContent = humanSize(file.size);
    info.appendChild(name);
    info.appendChild(size);
    // Полоса прогресса: видна только когда файл реально передаётся.
    const progress = registerChatFileProgress(file, {
      name: file.name || "",
      size: Number(file.size) || 0,
    });
    if (progress) {
      info.appendChild(progress);
    }

    const button = document.createElement("button");
    button.type = "button";
    button.className = "chat-download";
    // Свой файл в браузере/на смартфоне остаётся в памяти страницы: папки
    // загрузок у него нет, поэтому кнопка честно об этом сообщает.
    const ownInBrowser = own && !desktopApi();
    button.title = own
      ? ownInBrowser
        ? "Файл отправлен из этого окна и остаётся в его памяти"
        : "Открыть папку загрузок"
      : "Скачать файл";
    button.appendChild(iconNode("#i-download"));
    const label = document.createElement("span");
    label.textContent = own ? (ownInBrowser ? "Отправлено" : "Папка") : "Скачать";
    button.appendChild(label);
    button.addEventListener("click", () => downloadSharedFile(file, own));

    wrap.appendChild(info);
    wrap.appendChild(button);
    return wrap;
  }

  // ------------------------- Ссылки в сообщениях чата ----------------------- //
  // Адрес в тексте сообщения становится нажимаемым. Разметка собирается только
  // из текстовых узлов и ссылок: HTML из сообщения никогда не разбирается, а
  // ссылками считаются лишь http(s) и www (javascript:, data: и прочее остаются
  // обычным текстом).
  const CHAT_LINK_RE = /(?:https?:\/\/|www\.)(?:(?!https?:\/\/|www\.)[^\s<>"'`])+/gi;
  const CHAT_LINK_TAIL_RE = /[.,;:!?)\]}»"'\u2026]+$/;

  function chatLinkNode(href, label) {
    const link = document.createElement("a");
    link.className = "chat-link";
    link.href = href;
    link.textContent = label;
    link.target = "_blank";
    link.rel = "noopener noreferrer nofollow";
    link.title = href;
    link.addEventListener("click", (event) => {
      // В окне программы (pywebview) window.open не открывает системный браузер:
      // ссылку отдаём тому же мосту, что и приглашение.
      const api = desktopApi();
      if (api && typeof api.open_external === "function") {
        event.preventDefault();
        Promise.resolve(api.open_external(href)).catch(() => null);
      }
    });
    return link;
  }

  function appendChatText(element, text) {
    const value = String(text == null ? "" : text);
    if (!value) {
      return;
    }
    const re = new RegExp(CHAT_LINK_RE.source, CHAT_LINK_RE.flags);
    let index = 0;
    let match = re.exec(value);
    while (match) {
      const trimmed = String(match[0] || "").replace(CHAT_LINK_TAIL_RE, "");
      if (trimmed) {
        const href = /^www\./i.test(trimmed) ? "https://" + trimmed : trimmed;
        if (match.index > index) {
          element.appendChild(
            document.createTextNode(value.slice(index, match.index))
          );
        }
        element.appendChild(chatLinkNode(href, trimmed));
        index = match.index + trimmed.length;
      }
      match = re.exec(value);
    }
    if (index < value.length) {
      element.appendChild(document.createTextNode(value.slice(index)));
    }
  }

  function appendChatLine(options) {
    if (!ui.chatLog) {
      return null;
    }
    const opts = options || {};
    const line = document.createElement("div");
    line.className = "chat-line";
    if (opts.own) {
      line.classList.add("is-own");
    }
    if (opts.file) {
      line.classList.add("is-file");
    }
    if (opts.image) {
      line.classList.add("is-image");
    }
    line.dataset.kind = opts.file ? "file" : opts.image ? "image" : "text";
    if (opts.file) {
      line.__chatFile = opts.file;
    }
    if (opts.image) {
      line.__chatImage = opts.image;
    }

    const meta = document.createElement("div");
    meta.className = "chat-meta";
    const author = document.createElement("span");
    author.className = "chat-author";
    author.textContent = cleanName(opts.author || (opts.own ? state.name : ""));
    const time = document.createElement("span");
    time.className = "chat-time";
    time.textContent = chatTimestamp(opts.ts);
    meta.appendChild(author);
    meta.appendChild(time);
    line.appendChild(meta);

    if (opts.file) {
      line.appendChild(buildChatFileElement(opts.file, Boolean(opts.own)));
    } else if (opts.image) {
      line.appendChild(buildChatImageElement(opts.image));
    } else {
      const text = document.createElement("div");
      text.className = "chat-text";
      appendChatText(text, opts.text || "");
      line.appendChild(text);
    }

    if (ui.chatEmpty) {
      ui.chatEmpty.hidden = true;
    }
    ui.chatLog.appendChild(line);
    // Список сообщений не растёт бесконечно: длинный чат держит в памяти
    // сотни узлов и карточек файлов, а прокрутить дальше сотни сообщений
    // назад всё равно никто не станет.
    while (ui.chatLog.children.length > PERF_CHAT_LIMIT) {
      const first = ui.chatLog.firstElementChild;
      if (!first || first === ui.chatEmpty) {
        break;
      }
      releaseChatLine(first);
      first.remove();
    }
    ui.chatLog.scrollTop = ui.chatLog.scrollHeight;
    if (!state.chatOpen && !opts.own) {
      state.chatUnread += 1;
      updateChatBadge();
      playChatSound();
    }
    return line;
  }

  function certificateError(text) {
    const value = String(text || "").toLowerCase();
    // Обрыв TLS-соединения (в тексте ошибки тоже бывает «ssl») — не ошибка
    // сертификата: самоподписанный сертификат участника open_peer_url уже
    // обходит, а внешний браузер вместо карточки файл не откроем.
    return (
      value.includes("certificate_verify_failed") ||
      value.includes("certificate verify failed") ||
      value.includes("certificateerror") ||
      value.includes("сертификат")
    );
  }

  // Скачивание с прогрессом: fetch отдаёт поток байтов, поэтому в карточке
  // файла видно, сколько уже прошло. Chromium/Edge пишет поток прямо на диск
  // (File System Access API) — тогда размер файла не ограничен и память
  // вкладки не расходуется. Остальным браузерам остаётся сборка в памяти
  // (не больше DOWNLOAD_BLOB_LIMIT) или обычная ссылка на скачивание.
  // Возвращает true (сохранено), "cancelled" (остановлено кнопкой),
  // "failed" (поток оборвался — ссылку открывать не нужно) или false
  // (поток не получился с самого начала — открываем ссылку).
  const DOWNLOAD_BLOB_LIMIT = 1 * 1024 * 1024 * 1024;

  function canSaveToDisk() {
    return (
      typeof window.showSaveFilePicker === "function" &&
      window.isSecureContext === true
    );
  }

  // Прерывает чтение потока и запись на диск (кнопка «Отменить» в карточке).
  function stopDownloadStream(state) {
    if (!state || state.stopped) {
      return;
    }
    state.stopped = true;
    if (state.controller) {
      try {
        state.controller.abort();
      } catch (error) {
        /* сигнал уже снят */
      }
    }
    if (state.reader) {
      try {
        const pending = state.reader.cancel();
        if (pending && typeof pending.catch === "function") {
          pending.catch(() => {});
        }
      } catch (error) {
        /* поток уже закрыт */
      }
    }
    if (state.writer) {
      try {
        const pending = state.writer.abort();
        if (pending && typeof pending.catch === "function") {
          pending.catch(() => {});
        }
      } catch (error) {
        /* запись уже закрыта */
      }
    }
  }

  // Поток в выбранный файл на диске: размер не ограничен.
  async function downloadToDisk(file, url) {
    let handle = null;
    try {
      handle = await window.showSaveFilePicker({
        suggestedName: String((file && file.name) || "файл"),
      });
    } catch (error) {
      if (error && error.name === "AbortError") {
        // Диалог закрыли — скачивание ещё не начиналось.
        return "cancelled";
      }
      return false;
    }
    const state = {
      stopped: false,
      controller:
        typeof window.AbortController === "function"
          ? new window.AbortController()
          : null,
      reader: null,
      writer: null,
    };
    let response = null;
    try {
      response = await fetch(url, {
        cache: "no-store",
        signal: state.controller ? state.controller.signal : undefined,
      });
    } catch (error) {
      // CORS или сеть — открываем ссылку как раньше.
      return false;
    }
    if (!response || !response.ok || !response.body) {
      return false;
    }
    if (typeof response.body.getReader !== "function") {
      return false;
    }
    try {
      state.writer = await handle.createWritable();
    } catch (error) {
      return false;
    }
    state.reader = response.body.getReader();
    const known = Number(file && file.size) || 0;
    const header = Number(response.headers.get("content-length") || 0) || 0;
    const total = header || known;
    let done = 0;
    updateChatFileProgress(file, 0, total, "start");
    setChatFileCancel(file, () => stopDownloadStream(state));
    try {
      for (;;) {
        if (state.stopped) {
          break;
        }
        const part = await state.reader.read();
        if (part.done) {
          break;
        }
        if (part.value && part.value.length) {
          await state.writer.write(part.value);
          done += part.value.length;
          updateChatFileProgress(file, done, total, "run");
        }
      }
    } catch (error) {
      if (state.stopped || (error && error.name === "AbortError")) {
        updateChatFileProgress(file, done, total, "cancelled");
        showToast("Скачивание отменено");
        return "cancelled";
      }
      stopDownloadStream(state);
      updateChatFileProgress(file, done, total, "error");
      showToast("Скачивание прервано: проверьте связь с отправителем");
      return "failed";
    }
    if (state.stopped) {
      updateChatFileProgress(file, done, total, "cancelled");
      showToast("Скачивание отменено");
      return "cancelled";
    }
    try {
      await state.writer.close();
    } catch (error) {
      updateChatFileProgress(file, done, total, "error");
      showToast("Не удалось сохранить файл: диск недоступен");
      return "failed";
    }
    updateChatFileProgress(file, done, total || done, "done");
    return true;
  }

  async function downloadWithProgress(file) {
    const url = String((file && file.url) || "");
    if (!url) {
      return false;
    }
    if (typeof window.fetch !== "function" || !window.ReadableStream) {
      return false;
    }
    if (canSaveToDisk()) {
      const saved = await downloadToDisk(file, url);
      if (saved !== false) {
        return saved;
      }
      // Потоковую запись начать не удалось — пробуем обычный путь ниже.
    }
    const known = Number(file && file.size) || 0;
    if (known > DOWNLOAD_BLOB_LIMIT) {
      return false;
    }
    const state = {
      stopped: false,
      controller:
        typeof window.AbortController === "function"
          ? new window.AbortController()
          : null,
      reader: null,
      writer: null,
    };
    let response = null;
    try {
      response = await fetch(url, {
        cache: "no-store",
        signal: state.controller ? state.controller.signal : undefined,
      });
    } catch (error) {
      // CORS или сеть — открываем ссылку как раньше.
      return false;
    }
    if (!response || !response.ok || !response.body) {
      return false;
    }
    if (typeof response.body.getReader !== "function") {
      return false;
    }
    const header = Number(response.headers.get("content-length") || 0) || 0;
    const total = header || known;
    if (total > DOWNLOAD_BLOB_LIMIT) {
      return false;
    }
    state.reader = response.body.getReader();
    const chunks = [];
    let done = 0;
    updateChatFileProgress(file, 0, total, "start");
    setChatFileCancel(file, () => stopDownloadStream(state));
    try {
      for (;;) {
        if (state.stopped) {
          break;
        }
        const part = await state.reader.read();
        if (part.done) {
          break;
        }
        if (part.value) {
          chunks.push(part.value);
          done += part.value.length;
          updateChatFileProgress(file, done, total, "run");
        }
      }
    } catch (error) {
      if (state.stopped || (error && error.name === "AbortError")) {
        updateChatFileProgress(file, done, total, "cancelled");
        showToast("Скачивание отменено");
        return "cancelled";
      }
      updateChatFileProgress(file, done, total, "error");
      showToast("Скачивание прервано: проверьте связь с отправителем");
      return "failed";
    }
    if (state.stopped) {
      updateChatFileProgress(file, done, total, "cancelled");
      showToast("Скачивание отменено");
      return "cancelled";
    }
    const blob = new Blob(chunks, { type: "application/octet-stream" });
    const link = document.createElement("a");
    const objectUrl = URL.createObjectURL(blob);
    link.href = objectUrl;
    link.download = String((file && file.name) || "файл");
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 60000);
    updateChatFileProgress(file, done, total || done, "done");
    return true;
  }

  // Полоса прогресса для настольного приложения: мост помнит, сколько байт
  // уже записано на диск, а pywebview сам о ходе работы не уведомляет —
  // поэтому карточка спрашивает его раз в 300 мс, пока идёт скачивание.
  function startDesktopProgress(api, file, token, known) {
    if (typeof api.download_progress !== "function") {
      return () => {};
    }
    let busy = false;
    const timer = window.setInterval(async () => {
      if (busy) {
        return;
      }
      busy = true;
      try {
        const info = await api.download_progress(token);
        if (info && info.active) {
          const done = Number(info.done) || 0;
          const total = Number(info.total) || known || 0;
          updateChatFileProgress(file, done, total, "run");
        }
      } catch (error) {
        /* мост недоступен — полоса просто не двигается */
      }
      busy = false;
    }, 300);
    return () => window.clearInterval(timer);
  }

  // Мост приложения для смартфона: WebView не сохраняет файлы сам (blob-ссылки
  // и <a download> в нём не работают), поэтому загрузку выполняет системный
  // DownloadManager через ShellBridge.saveFile.
  function androidShellBridge() {
    const bridge = window.GarnyShell;
    if (!bridge || typeof bridge.saveFile !== "function") {
      return null;
    }
    return bridge;
  }

  // Системное мини-окно Android («картинка в картинке», API 26+): кнопка
  // «Мини-окно» в кинозале сворачивает всё приложение в плавающее окно.
  function androidPipBridge() {
    const bridge = androidShellBridge();
    if (!bridge || typeof bridge.enterPip !== "function") {
      return null;
    }
    if (typeof bridge.isPipSupported === "function") {
      try {
        if (!bridge.isPipSupported()) {
          return null;
        }
      } catch (error) {
        return null;
      }
    }
    return bridge;
  }

  // Звук звонка в оболочке: разговорный режим и гарнитура (Bluetooth/провод).
  function androidCallAudio(start) {
    const bridge = androidShellBridge();
    if (!bridge) {
      return;
    }
    const name = start ? "startCallAudio" : "stopCallAudio";
    if (typeof bridge[name] !== "function") {
      return;
    }
    try {
      bridge[name]();
    } catch (error) {
      /* мост недоступен */
    }
  }

  // Кнопка «Динамик / У уха» в звонке: в APK переключает звук между основным
  // динамиком и разговорным. Гарнитура важнее выбора — её сообщает оболочка.
  function androidAudioRouteBridge() {
    const bridge = androidShellBridge();
    if (!bridge || typeof bridge.setMainSpeaker !== "function") {
      return null;
    }
    return bridge;
  }

  const AUDIO_ROUTE_TITLES = {
    speaker: "Звук: основной динамик",
    earpiece: "Звук: разговорный динамик",
    headset: "Звук: наушники",
  };

  const AUDIO_ROUTE_CAPTIONS = {
    speaker: "Динамик",
    earpiece: "У уха",
    headset: "Наушники",
  };

  // Приводит кнопку к маршруту: "speaker" | "earpiece" | "headset".
  function syncAudioRouteButton(route) {
    if (!ui.audioRouteBtn) {
      return;
    }
    const value = route === "earpiece" || route === "headset" ? route : "speaker";
    state.audioRoute = value;
    ui.audioRouteBtn.classList.toggle("is-speaker", value === "speaker");
    ui.audioRouteBtn.classList.toggle("is-earpiece", value === "earpiece");
    ui.audioRouteBtn.classList.toggle("is-headset", value === "headset");
    const title = t(AUDIO_ROUTE_TITLES[value] || AUDIO_ROUTE_TITLES.speaker);
    ui.audioRouteBtn.title = title;
    ui.audioRouteBtn.setAttribute("aria-label", title);
    if (ui.audioRouteCaption) {
      ui.audioRouteCaption.textContent = t(
        AUDIO_ROUTE_CAPTIONS[value] || AUDIO_ROUTE_CAPTIONS.speaker
      );
    }
  }

  // Выбор звука звонка: true — основной динамик, false — разговорный.
  // Желание пользователя хранится отдельно от фактического маршрута: система
  // может вернуть «у уха», но повторы должны просить именно выбранный звук.
  function applyAndroidAudioRoute(preferMainSpeaker) {
    const wanted = preferMainSpeaker ? "speaker" : "earpiece";
    state.audioRouteWanted = wanted;
    const bridge = androidAudioRouteBridge();
    if (!bridge) {
      return;
    }
    let route = "";
    try {
      route = String(bridge.setMainSpeaker(Boolean(preferMainSpeaker)) || "");
    } catch (error) {
      route = "";
    }
    if (route) {
      syncAudioRouteButton(route);
    }
  }

  // Читает маршрут из оболочки: система могла переключить звук сама.
  function syncAudioRouteFromBridge() {
    const bridge = androidAudioRouteBridge();
    if (!bridge || typeof bridge.getAudioRoute !== "function") {
      return;
    }
    let route = "";
    try {
      route = String(bridge.getAudioRoute() || "");
    } catch (error) {
      route = "";
    }
    if (route) {
      syncAudioRouteButton(route);
    }
  }

  function cancelAndroidAudioRoute() {
    if (Array.isArray(state.audioRouteTimers)) {
      state.audioRouteTimers.forEach((timer) => window.clearTimeout(timer));
      state.audioRouteTimers = [];
    }
  }

  // Нативная оболочка сама повторяет выбор маршрута после старта звонка
  // (и сама ограничивает число поправок, чтобы телефон не подтормаживал от
  // постоянного переключения звука). Интерфейсу остаётся один поздний опрос:
  // он приводит кнопку к фактическому маршруту (например, наушникам).
  function scheduleAndroidAudioRoute() {
    cancelAndroidAudioRoute();
    state.audioRouteTimers = [900].map((delay) =>
      window.setTimeout(() => {
        if (!state.inCall) {
          return;
        }
        syncAudioRouteFromBridge();
      }, delay)
    );
  }

  // Клик по кнопке звука: меняет «основной динамик» на «у уха» и обратно.
  // Подключённая гарнитура важнее выбора: тогда оболочка оставляет звук в
  // наушниках, и тост говорит именно об этом.
  function toggleAudioRoute() {
    if (!androidAudioRouteBridge()) {
      showToast("Переключение звука доступно в приложении GarnyDS");
      return;
    }
    // Отложенные подтверждения не должны спорить с ручным выбором.
    cancelAndroidAudioRoute();
    const next = state.audioRouteWanted === "speaker" ? "earpiece" : "speaker";
    applyAndroidAudioRoute(next === "speaker");
    const shown = state.audioRoute === "headset" ? "headset" : state.audioRouteWanted;
    showToast(t(AUDIO_ROUTE_TITLES[shown] || AUDIO_ROUTE_TITLES.speaker));
  }

  // Абсолютная ссылка на файл своего сервера. Мост принимает только адреса
  // 127.0.0.1/localhost и путь /api/files/, поэтому адрес собирается заново из
  // fileId, а не берётся из объявления.
  function localFileContentUrl(fileId) {
    const id = String(fileId || "").trim();
    const origin = String((window.location && window.location.origin) || "");
    if (!id || !/^https?:\/\//i.test(origin)) {
      return "";
    }
    return `${origin}/api/files/${encodeURIComponent(id)}/content`;
  }

  async function downloadSharedFile(file, own) {
    if (!file) {
      return;
    }
    const api = desktopApi();
    const bridge = androidShellBridge();
    if (own) {
      if (api && typeof api.open_downloads === "function") {
        try {
          await api.open_downloads();
          return;
        } catch (error) {
          /* папка недоступна */
        }
      }
      showToast(
        state.androidShell
          ? "Этот файл уже лежит в памяти телефона"
          : "Этот файл уже лежит на вашем компьютере"
      );
      return;
    }
    if (!file.url) {
      showToast("Ссылка на файл недоступна");
      return;
    }
    // Смартфон: отдаём загрузку приложению. Локальная ссылка идёт первой —
    // сервер телефона сам возьмёт файл у владельца; если он ещё не знает
    // файл, используется ссылка сервера комнаты из объявления.
    if (bridge) {
      const target = localFileContentUrl(file.fileId) || String(file.url || "");
      const total = Number(file.size) || 0;
      setChatStatus(`Сохраняю ${file.name || "файл"}…`);
      updateChatFileProgress(file, 0, total, "start");
      let started = false;
      try {
        started = Boolean(bridge.saveFile(target, String(file.name || "")));
      } catch (error) {
        started = false;
      }
      setChatStatus("");
      if (started) {
        updateChatFileProgress(file, total, total, "done");
        showToast(`Сохраняю в «Загрузки»: ${file.name || "файл"}`);
        return;
      }
      updateChatFileProgress(file, 0, total, "error");
      showToast("Не удалось сохранить файл на телефон");
      return;
    }
    if (api && typeof api.download_file === "function") {
      const startedSize = Number(file.size) || 0;
      setChatStatus(`Скачиваю ${file.name || "файл"}…`);
      updateChatFileProgress(file, 0, startedSize, "start");
      // «Отменить»: мост получает токен и по нему прерывает чтение потока.
      const token = chatFileKey(file);
      setChatFileCancel(file, () => {
        if (typeof api.cancel_download === "function") {
          try {
            const pending = api.cancel_download(token);
            if (pending && typeof pending.catch === "function") {
              pending.catch(() => {});
            }
          } catch (error) {
            /* мост недоступен */
          }
        }
      });
      // Ход загрузки мост не присылает сам: карточка опрашивает его, пока
      // идёт скачивание, и полоса показывает реально записанные байты.
      const stopProgress = startDesktopProgress(api, file, token, startedSize);
      try {
        const result = await api.download_file(file.url, file.name || "", token);
        stopProgress();
        setChatStatus("");
        if (result && result.ok) {
          const saved = Number(result.size) || startedSize;
          updateChatFileProgress(file, saved, saved, "done");
          showToast(
            `Сохранено: ${result.path || file.name} (${humanSize(result.size)})`
          );
        } else if (result && result.stopped) {
          updateChatFileProgress(file, 0, startedSize, "cancelled");
          showToast("Скачивание отменено");
        } else if (result && result.cancelled) {
          updateChatFileProgress(file, 0, startedSize, "cancelled");
          showToast("Скачивание отменено");
        } else {
          const message = String((result && result.error) || "ошибка");
          updateChatFileProgress(file, 0, startedSize, "error");
          // Внешний браузер здесь не открываем: файл качается внутри
          // приложения, а сбой показываем прямо в карточке.
          if (certificateError(message)) {
            showToast("Сертификат участника отклонён — файл не скачан, повторите");
          } else {
            // 502/503 — компьютер отправителя закрыт снаружи. Сервер сам
            // переключается на поток через комнату, поэтому подсказываем, что
            // делать, если и он не помог: передать файл заново.
            const blocked = /50[23]|недоступ|не отвечает/i.test(message);
            showToast(
              blocked
                ? "Отправитель недоступен: попросите передать файл заново"
                : `Не удалось скачать: ${message}`
            );
          }
        }
      } catch (error) {
        stopProgress();
        setChatStatus("");
        updateChatFileProgress(file, 0, startedSize, "error");
        showToast("Не удалось скачать файл");
      }
      return;
    }
    const outcome = await downloadWithProgress(file);
    if (outcome === "cancelled") {
      // Остановлено кнопкой: ссылку в новой вкладке не открываем.
      return;
    }
    if (outcome === "failed") {
      // Поток оборвался: карточка уже показала ошибку, браузер не открываем.
      return;
    }
    if (outcome) {
      showToast(`Сохранено: ${file.name || "файл"}`);
      return;
    }
    if (api) {
      // Приложение: внешний браузер не подменяет карточку с прогрессом.
      showToast("Не удалось скачать файл");
      return;
    }
    showToast("Скачивание открыто в браузере");
    window.open(file.url, "_blank", "noopener");
  }

  // --------------------------- E2EE текстового чата ------------------------ //
  // Ключ AES-GCM 256 выводится из пароля комнаты через PBKDF2-SHA256 с
  // фиксированной солью комнаты. Сервер видит только шифртекст ("gds1...."),
  // поэтому прочитать сообщения может лишь тот, кто знает пароль.
  const chatKeyCache = new Map();

  function chatCryptoAvailable() {
    return Boolean(
      window.crypto &&
        window.crypto.subtle &&
        typeof window.crypto.subtle.deriveKey === "function" &&
        typeof TextEncoder === "function"
    );
  }

  function bytesToBase64(bytes) {
    let binary = "";
    for (let index = 0; index < bytes.length; index += 1) {
      binary += String.fromCharCode(bytes[index]);
    }
    return window.btoa(binary);
  }

  function base64ToBytes(text) {
    const binary = window.atob(String(text || ""));
    const bytes = new Uint8Array(binary.length);
    for (let index = 0; index < binary.length; index += 1) {
      bytes[index] = binary.charCodeAt(index);
    }
    return bytes;
  }

  async function deriveChatKey(password) {
    const secret = String(password || "");
    if (!secret || !chatCryptoAvailable()) {
      return null;
    }
    if (chatKeyCache.has(secret)) {
      return chatKeyCache.get(secret);
    }
    const encoder = new TextEncoder();
    const base = await window.crypto.subtle.importKey(
      "raw",
      encoder.encode(secret),
      "PBKDF2",
      false,
      ["deriveKey"]
    );
    const key = await window.crypto.subtle.deriveKey(
      {
        name: "PBKDF2",
        salt: encoder.encode(E2EE_SALT),
        iterations: E2EE_ITERATIONS,
        hash: "SHA-256",
      },
      base,
      { name: "AES-GCM", length: 256 },
      false,
      ["encrypt", "decrypt"]
    );
    chatKeyCache.set(secret, key);
    return key;
  }

  async function prepareChatCrypto(password) {
    state.e2eePassword = String(password || "").trim().slice(0, MAX_ROOM_PASSWORD);
    state.e2eeKey = null;
    state.e2eeReady = false;
    if (!state.e2eePassword) {
      return false;
    }
    try {
      state.e2eeKey = await deriveChatKey(state.e2eePassword);
    } catch (error) {
      state.e2eeKey = null;
    }
    state.e2eeReady = Boolean(state.e2eeKey);
    return state.e2eeReady;
  }

  async function encryptChatText(text) {
    const key = state.e2eeKey;
    if (!key) {
      return String(text || "");
    }
    const iv = window.crypto.getRandomValues(new Uint8Array(12));
    const data = new TextEncoder().encode(String(text || ""));
    const cipher = await window.crypto.subtle.encrypt(
      { name: "AES-GCM", iv },
      key,
      data
    );
    return (
      E2EE_PREFIX +
      bytesToBase64(iv) +
      "." +
      bytesToBase64(new Uint8Array(cipher))
    );
  }

  async function decryptChatText(text) {
    const raw = String(text || "");
    if (raw.indexOf(E2EE_PREFIX) !== 0) {
      return raw;
    }
    const key = state.e2eeKey;
    if (!key) {
      return null;
    }
    const payload = raw.slice(E2EE_PREFIX.length);
    const dot = payload.indexOf(".");
    if (dot <= 0) {
      return null;
    }
    try {
      const iv = base64ToBytes(payload.slice(0, dot));
      const data = base64ToBytes(payload.slice(dot + 1));
      const plain = await window.crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, data);
      return new TextDecoder().decode(plain);
    } catch (error) {
      return null;
    }
  }

  function sendChat(rawText) {
    const limit = state.e2eeKey ? E2EE_TEXT_LIMIT : CHAT_TEXT_LIMIT;
    const text = String(rawText || "")
      .replace(/\r\n/g, "\n")
      .replace(/\n{4,}/g, "\n\n\n")
      .trim()
      .slice(0, limit);
    if (!text) {
      return false;
    }
    if (!state.inCall) {
      showToast("Чат доступен внутри звонка");
      return false;
    }
    const online = Boolean(state.ws && state.ws.readyState === WebSocket.OPEN);
    appendChatLine({ own: true, author: state.name, text, ts: Date.now() });
    if (!online) {
      setChatStatus("Нет связи с комнатой — сообщение осталось локально");
      return false;
    }
    setChatStatus("");
    // Шифруем перед отправкой: сервер пересылает только шифртекст.
    encryptChatText(text)
      .then((payload) => {
        if (!sendSignal({ type: "chat", text: payload })) {
          setChatStatus("Нет связи с комнатой — сообщение осталось локально");
        }
      })
      .catch(() => {
        setChatStatus("Не удалось зашифровать сообщение — оно не отправлено");
      });
    return true;
  }
  async function onChatMessage(message) {
    const raw = String(message.text || "").trim();
    if (!raw) {
      return;
    }
    let text = await decryptChatText(raw);
    if (text === null) {
      text = "🔒 Зашифрованное сообщение — введите пароль комнаты, чтобы прочитать";
    } else {
      text = String(text).trim();
      if (!text) {
        return;
      }
    }
    const peer = state.peers.get(message.from);
    if (peer && message.fromName) {
      const clean = cleanName(message.fromName);
      if (clean !== peer.name) {
        peer.name = clean;
        updatePeerCard(peer);
        updateRoomStatus();
      }
    }
    const author = cleanName(peer ? peer.name : message.name || message.fromName);
    appendChatLine({ author, text, ts: Date.now() });
  }

  function onFileMessage(message) {
    const fileId = String(message.fileId || "");
    // Файл кинозала объявляется ради сервера: в чате он не показывается.
    if (String(message.kind || "chat") === "cinema") {
      return;
    }
    // Ссылку собирает сервер комнаты: адрес отправителя в сообщении не нужен.
    const url = fileUrl(fileId, "content") || String(message.url || "");
    if (!url) {
      return;
    }
    const peer = state.peers.get(message.from);
    if (peer && message.fromName) {
      const clean = cleanName(message.fromName);
      if (clean !== peer.name) {
        peer.name = clean;
        updatePeerCard(peer);
        updateRoomStatus();
      }
    }
    const author = cleanName(peer ? peer.name : message.fromName);
    appendChatLine({
      author,
      ts: Date.now(),
      file: {
        fileId,
        name: String(message.name || "файл"),
        size: Number(message.size) || 0,
        url,
        kind: String(message.kind || "chat"),
      },
    });
  }

  // ------------------------- Картинки в чате -------------------------------- //
  // Скриншот (Win+Shift+S) или картинка из буфера (Ctrl+V) уходят в память
  // сервера комнаты (/api/chat/images): на диск не пишется ничего — ни у
  // отправителя, ни у хоста, ни у получателей. Лента держит только последние
  // CHAT_IMAGE_LIMIT картинок: при добавлении новой самая старая строка
  // удаляется, её objectURL освобождается.

  function chatImageUrl(imageId) {
    const id = String(imageId || "").trim();
    if (!id) {
      return "";
    }
    return roomUrl(`/api/chat/images/${encodeURIComponent(id)}`);
  }

  function chatImageTypeSupported(type) {
    return CHAT_IMAGE_TYPES.indexOf(String(type || "").toLowerCase()) >= 0;
  }

  // Картинка ли это: сначала по MIME-типу (браузер сообщает его при вставке из
  // буфера и перетаскивании), затем по расширению имени файла — при
  // перетаскивании из проводника тип часто пустой.
  function chatImageMimeOf(name, type) {
    const kind = String(type || "").toLowerCase().split(";")[0].trim();
    if (kind.indexOf("image/") === 0) {
      return kind;
    }
    const text = String(name || "").toLowerCase();
    const dot = text.lastIndexOf(".");
    const ext = dot >= 0 ? text.slice(dot + 1) : "";
    return CHAT_IMAGE_EXT[ext] || "";
  }

  // Окно программы: при перетаскивании из проводника браузер не отдаёт байты
  // файла, поэтому картинка читается в память своим сервером
  // (/api/chat/images/from-path) — на диск ничего не пишется.
  async function sendChatImageFromPath(path) {
    const target = String(path || "").trim();
    if (!target) {
      return false;
    }
    let blob = null;
    try {
      const response = await fetch("/api/chat/images/from-path", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: target }),
        cache: "no-store",
      });
      if (response.ok) {
        blob = await response.blob();
      }
    } catch (error) {
      blob = null;
    }
    if (!blob || !blob.size) {
      return false;
    }
    return sendChatImage(blob);
  }

  function canvasToBlob(canvas, type, quality) {
    return new Promise((resolve) => {
      try {
        canvas.toBlob(
          (blob) => resolve(blob || null),
          type,
          quality
        );
      } catch (error) {
        resolve(null);
      }
    });
  }

  // Декодирует картинку в памяти вкладки: createImageBitmap быстрее, <img>
  // нужен как запасной путь для старых движков и необычных форматов.
  async function decodeChatImage(blob) {
    if (typeof window.createImageBitmap === "function") {
      try {
        const bitmap = await window.createImageBitmap(blob);
        return {
          width: bitmap.width || 0,
          height: bitmap.height || 0,
          source: bitmap,
          release: () => {
            try {
              bitmap.close();
            } catch (error) {
              /* уже закрыт */
            }
          },
        };
      } catch (error) {
        /* пробуем через <img> */
      }
    }
    return new Promise((resolve) => {
      const url = URL.createObjectURL(blob);
      const img = new Image();
      img.onload = () => {
        resolve({
          width: img.naturalWidth || img.width || 0,
          height: img.naturalHeight || img.height || 0,
          source: img,
          release: () => URL.revokeObjectURL(url),
        });
      };
      img.onerror = () => {
        URL.revokeObjectURL(url);
        resolve(null);
      };
      img.src = url;
    });
  }

  // Готовит картинку к отправке: большой скриншот сжимается в WebP (запасной
  // вариант — JPEG) и уменьшается до CHAT_IMAGE_MAX_SIDE по длинной стороне.
  // Всё происходит в памяти вкладки — файлов на диске не появляется.
  async function prepareChatImage(source) {
    if (!source || typeof source.size !== "number" || !source.size) {
      showToast("Картинка пустая — нечего отправлять");
      return null;
    }
    const type = String(source.type || "").toLowerCase();
    if (type && type.indexOf("image/") !== 0) {
      showToast("В буфере не картинка");
      return null;
    }
    const decoded = await decodeChatImage(source);
    if (!decoded || !decoded.width || !decoded.height) {
      showToast("Формат картинки не поддерживается");
      return null;
    }
    try {
      const fitsSize = source.size <= CHAT_IMAGE_MAX_BYTES;
      const longSide = Math.max(decoded.width, decoded.height);
      const scale = Math.min(1, CHAT_IMAGE_MAX_SIDE / longSide);
      if (type === "image/gif") {
        if (!fitsSize) {
          showToast("GIF больше 6 МБ — уменьшите его или пришлите скриншот");
          return null;
        }
        return {
          blob: source,
          width: decoded.width,
          height: decoded.height,
          mime: "image/gif",
        };
      }
      if (fitsSize && scale === 1 && chatImageTypeSupported(type)) {
        return {
          blob: source,
          width: decoded.width,
          height: decoded.height,
          mime: type,
        };
      }
      const width = Math.max(1, Math.round(decoded.width * scale));
      const height = Math.max(1, Math.round(decoded.height * scale));
      const canvas = document.createElement("canvas");
      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext("2d");
      if (!ctx) {
        return {
          blob: source,
          width: decoded.width,
          height: decoded.height,
          mime: type || "image/png",
        };
      }
      ctx.drawImage(decoded.source, 0, 0, width, height);
      let out = await canvasToBlob(canvas, "image/webp", 0.86);
      if (!out) {
        out = await canvasToBlob(canvas, "image/jpeg", 0.86);
      }
      if (!out) {
        showToast("Не удалось подготовить картинку");
        return null;
      }
      let quality = 0.86;
      while (out.size > CHAT_IMAGE_MAX_BYTES && quality > 0.45) {
        quality -= 0.12;
        const next = await canvasToBlob(
          canvas,
          String(out.type || "image/webp"),
          quality
        );
        if (!next) {
          break;
        }
        out = next;
      }
      if (out.size > CHAT_IMAGE_MAX_BYTES) {
        showToast(CHAT_IMAGE_HINT);
        return null;
      }
      return {
        blob: out,
        width,
        height,
        mime: String(out.type || "image/webp"),
      };
    } finally {
      decoded.release();
    }
  }

  // Отправка картинки в чат: сначала байты в память сервера комнаты, затем
  // объявление по WebSocket. В самом WS байтов нет — только imageId.
  async function sendChatImage(source) {
    if (!state.inCall) {
      showToast("Картинками можно делиться внутри звонка");
      return false;
    }
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      showToast("Нет связи с комнатой — картинка не отправлена");
      return false;
    }
    const prepared = await prepareChatImage(source);
    if (!prepared) {
      return false;
    }
    if (!state.chatOpen) {
      setChatOpen(true, false);
    }
    setChatStatus("Отправляю картинку…");
    const query = `w=${prepared.width}&h=${prepared.height}`;
    let payload = null;
    try {
      const response = await fetch(`${roomUrl("/api/chat/images")}?${query}`, {
        method: "POST",
        headers: { "Content-Type": prepared.mime },
        body: prepared.blob,
        cache: "no-store",
      });
      if (!response.ok) {
        let detail = "HTTP " + response.status;
        try {
          const data = await response.json();
          if (data && data.detail) {
            detail = String(data.detail);
          }
        } catch (error) {
          /* ответ не JSON */
        }
        throw new Error(detail);
      }
      payload = await response.json();
    } catch (error) {
      setChatStatus("");
      showToast(
        `Не удалось отправить картинку: ${(error && error.message) || "ошибка"}`
      );
      return false;
    }
    const imageId = String((payload && payload.imageId) || "").trim();
    if (!imageId) {
      setChatStatus("");
      showToast("Сервер комнаты не принял картинку");
      return false;
    }
    const width = Number(payload.width) || prepared.width;
    const height = Number(payload.height) || prepared.height;
    const size = Number(payload.size) || prepared.blob.size;
    const sent = sendSignal({
      type: "image",
      imageId,
      width,
      height,
      size,
    });
    setChatStatus(sent ? "" : "Картинка принята, но связь с комнатой отсутствует");
    // Своя строка рисуется сразу из локального blob: лишний запрос не нужен.
    const url = URL.createObjectURL(prepared.blob);
    const line = appendChatLine({
      own: true,
      author: state.name,
      ts: Date.now(),
      image: { imageId, width, height, size },
    });
    showChatImageLine(line, imageId, url, prepared.mime);
    showToast("Картинка отправлена в чат");
    return sent;
  }

  function buildChatImageElement(image) {
    const wrap = document.createElement("div");
    wrap.className = "chat-image-wrap";
    wrap.dataset.imageId = String(image.imageId || "");
    const card = document.createElement("button");
    card.type = "button";
    card.className = "chat-image";
    card.dataset.imageId = String(image.imageId || "");
    card.title = "Открыть картинку";
    card.setAttribute("aria-label", "Открыть картинку");
    const hint = document.createElement("span");
    hint.className = "chat-image-hint";
    hint.textContent = "Загрузка картинки…";
    const img = document.createElement("img");
    img.className = "chat-image-preview";
    img.alt = "Картинка из чата";
    img.decoding = "async";
    img.draggable = false;
    img.hidden = true;
    card.appendChild(hint);
    card.appendChild(img);
    card.addEventListener("click", () => {
      openImageViewer(card.dataset.imageId || "");
    });
    // Маленькая кнопка скачивания поверх превью: появляется, когда байты
    // картинки уже в памяти вкладки. Клик не открывает просмотрщик.
    const save = document.createElement("button");
    save.type = "button";
    save.className = "chat-image-save";
    save.title = "Скачать картинку";
    save.setAttribute("aria-label", "Скачать картинку");
    save.hidden = true;
    save.appendChild(iconNode("#i-download"));
    save.addEventListener("click", (event) => {
      event.stopPropagation();
      downloadChatImage(wrap.dataset.imageId || "");
    });
    wrap.appendChild(card);
    wrap.appendChild(save);
    return wrap;
  }

  // Показывает картинку в строке ленты и запоминает её objectURL.
  function showChatImageLine(line, imageId, url, mime) {
    if (!line || !line.isConnected) {
      URL.revokeObjectURL(url);
      return;
    }
    const card = line.querySelector(".chat-image");
    const img = card ? card.querySelector(".chat-image-preview") : null;
    const hint = card ? card.querySelector(".chat-image-hint") : null;
    if (!img) {
      URL.revokeObjectURL(url);
      return;
    }
    img.src = url;
    img.hidden = false;
    if (hint) {
      hint.hidden = true;
    }
    const save = line.querySelector(".chat-image-save");
    if (save) {
      save.hidden = false;
    }
    card.classList.remove("is-unavailable");
    card.classList.add("is-ready");
    rememberChatImage(imageId, line, url, mime);
  }

  function rememberChatImage(imageId, line, url, mime) {
    const id = String(imageId || "");
    if (!id) {
      URL.revokeObjectURL(url);
      return;
    }
    state.chatImages.set(id, { line, url, mime: String(mime || "") });
    state.chatImageOrder = state.chatImageOrder.filter((item) => item !== id);
    state.chatImageOrder.push(id);
    trimChatImages();
  }

  // Имя файла при скачивании картинки: короткий id и правильное расширение.
  function chatImageFileName(imageId, mime) {
    const ext =
      {
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/gif": "gif",
        "image/webp": "webp",
        "image/bmp": "bmp",
      }[String(mime || "").toLowerCase().split(";")[0].trim()] || "img";
    const id = String(imageId || "").replace(/[^0-9a-z]/gi, "").slice(0, 8);
    return `garnyds-${id || "image"}.${ext}`;
  }

  // Скачивание картинки из чата: в окне программы — системный диалог
  // сохранения (как у файлов), на телефоне — мост приложения, в браузере —
  // обычная загрузка из памяти вкладки. На диск сервера ничего не пишется.
  async function downloadChatImage(imageId) {
    const id = String(imageId || "").trim();
    const entry = id ? state.chatImages.get(id) : null;
    if (!entry || !entry.url) {
      showToast("Картинка уже недоступна");
      return;
    }
    const name = chatImageFileName(id, entry.mime);
    const link = chatImageUrl(id);
    const bridge = androidShellBridge();
    if (bridge) {
      let started = false;
      try {
        started = Boolean(bridge.saveFile(link, name));
      } catch (error) {
        started = false;
      }
      showToast(
        started
          ? `Сохраняю в «Загрузки»: ${name}`
          : "Не удалось сохранить картинку на телефон"
      );
      return;
    }
    const api = desktopApi();
    if (api && typeof api.download_file === "function" && link) {
      setChatStatus(`Скачиваю ${name}…`);
      let result = null;
      try {
        result = await api.download_file(link, name, `chat-image:${id}`);
      } catch (error) {
        result = { ok: false, error: (error && error.message) || "ошибка" };
      }
      setChatStatus("");
      if (result && result.ok) {
        showToast(`Сохранено: ${result.path || name}`);
      } else if (!(result && result.cancelled)) {
        showToast(
          `Не удалось сохранить картинку: ${(result && result.error) || "ошибка"}`
        );
      }
      return;
    }
    const anchor = document.createElement("a");
    anchor.href = entry.url;
    anchor.download = name;
    anchor.rel = "noopener";
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
  }

  // В ленте и в памяти вкладки остаются только последние CHAT_IMAGE_LIMIT
  // картинок: самая старая строка исчезает вместе со своим objectURL.
  function trimChatImages() {
    while (state.chatImageOrder.length > CHAT_IMAGE_LIMIT) {
      const oldId = state.chatImageOrder.shift();
      const entry = state.chatImages.get(oldId);
      if (state.viewerImage === oldId) {
        closeImageViewer();
      }
      state.chatImages.delete(oldId);
      if (entry && entry.url) {
        try {
          URL.revokeObjectURL(entry.url);
        } catch (error) {
          /* уже освобождён */
        }
      }
      if (entry && entry.line) {
        entry.line.remove();
      }
    }
  }

  function forgetChatImage(imageId) {
    const id = String(imageId || "");
    const entry = state.chatImages.get(id);
    if (!entry) {
      return;
    }
    state.chatImages.delete(id);
    state.chatImageOrder = state.chatImageOrder.filter((item) => item !== id);
    if (state.viewerImage === id) {
      closeImageViewer();
    }
    if (entry.url) {
      try {
        URL.revokeObjectURL(entry.url);
      } catch (error) {
        /* уже освобождён */
      }
    }
  }

  // Строка выпадает из ленты (лимит сообщений) — её картинку больше не открыть.
  function releaseChatLine(line) {
    if (!line) {
      return;
    }
    const image = line.__chatImage;
    const id = image && image.imageId ? String(image.imageId) : "";
    if (!id) {
      return;
    }
    const entry = state.chatImages.get(id);
    if (entry && entry.line === line) {
      forgetChatImage(id);
    }
  }

  function markChatImageUnavailable(line) {
    const card = line ? line.querySelector(".chat-image") : null;
    if (!card) {
      return;
    }
    const hint = card.querySelector(".chat-image-hint");
    const save = line.querySelector(".chat-image-save");
    if (save) {
      save.hidden = true;
    }
    card.classList.add("is-unavailable");
    card.classList.remove("is-ready");
    card.disabled = true;
    card.title = "";
    card.setAttribute("aria-label", "Картинка недоступна");
    if (hint) {
      hint.hidden = false;
      hint.textContent = "Картинка недоступна";
    }
  }

  function onImageMessage(message) {
    const imageId = String(message.imageId || "").trim();
    if (!imageId || state.chatImages.has(imageId)) {
      return;
    }
    const peer = state.peers.get(message.from);
    if (peer && message.fromName) {
      const clean = cleanName(message.fromName);
      if (clean !== peer.name) {
        peer.name = clean;
        updatePeerCard(peer);
        updateRoomStatus();
      }
    }
    const author = cleanName(peer ? peer.name : message.fromName);
    const image = {
      imageId,
      width: Number(message.width) || 0,
      height: Number(message.height) || 0,
      size: Number(message.size) || 0,
    };
    const line = appendChatLine({ author, ts: Date.now(), image });
    loadChatImage(imageId, line).catch(() => {
      /* недоступность уже показана в карточке */
    });
  }

  // Байты картинки забираются из памяти сервера комнаты и сразу превращаются
  // в objectURL: браузер ничего не сохраняет на диск.
  async function loadChatImage(imageId, line) {
    let url = "";
    let mime = "";
    try {
      const response = await fetch(chatImageUrl(imageId), { cache: "no-store" });
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      const blob = await response.blob();
      mime = String(blob.type || "");
      url = URL.createObjectURL(blob);
    } catch (error) {
      markChatImageUnavailable(line);
      return;
    }
    showChatImageLine(line, imageId, url, mime);
  }

  // ------------------------ Просмотрщик картинок ----------------------------- //
  // Полноэкранный просмотр поверх окна: без скачивания и без новых вкладок.
  // Клик по фону или Esc закрывает, клик по самой картинке — 1:1.

  function openImageViewer(imageId) {
    const id = String(imageId || "");
    const entry = state.chatImages.get(id);
    if (!entry || !entry.url || !ui.imageViewer || !ui.imageViewerImg) {
      showToast("Картинка уже недоступна");
      return;
    }
    state.viewerImage = id;
    ui.imageViewer.classList.remove("is-zoomed");
    ui.imageViewerImg.src = entry.url;
    if (ui.imageViewerCaption) {
      const authorEl = entry.line ? entry.line.querySelector(".chat-author") : null;
      const author = authorEl ? authorEl.textContent.trim() : "";
      ui.imageViewerCaption.textContent = author
        ? `Картинка от ${author}`
        : "Картинка из чата";
    }
    ui.imageViewer.hidden = false;
    syncImageViewerFullscreen();
    if (ui.imageViewerClose && ui.imageViewerClose.focus) {
      ui.imageViewerClose.focus();
    }
  }

  function closeImageViewer() {
    state.viewerImage = "";
    if (!ui.imageViewer) {
      return;
    }
    ui.imageViewer.hidden = true;
    ui.imageViewer.classList.remove("is-zoomed");
    if (ui.imageViewerImg) {
      ui.imageViewerImg.removeAttribute("src");
    }
    exitImageViewerFullscreen();
  }

  // Полноэкранный просмотр: кнопка «На весь экран» прячется, слева сверху
  // появляется «Свернуть» — вторая кнопка на одном месте не нужна.
  function syncImageViewerFullscreen() {
    const full = Boolean(ui.imageViewer) && document.fullscreenElement === ui.imageViewer;
    if (ui.imageViewer) {
      ui.imageViewer.classList.toggle("is-fullscreen", full);
    }
    if (ui.imageViewerFull) {
      ui.imageViewerFull.hidden = full;
    }
    if (ui.imageViewerRestore) {
      ui.imageViewerRestore.hidden = !full;
    }
  }

  function exitImageViewerFullscreen() {
    if (!document.fullscreenElement || !document.exitFullscreen) {
      syncImageViewerFullscreen();
      return;
    }
    try {
      const pending = document.exitFullscreen();
      if (pending && typeof pending.catch === "function") {
        pending.catch(() => syncImageViewerFullscreen());
      }
    } catch (error) {
      syncImageViewerFullscreen();
    }
  }

  function toggleImageViewerFullscreen() {
    if (!ui.imageViewer) {
      return;
    }
    if (document.fullscreenElement) {
      exitImageViewerFullscreen();
      return;
    }
    if (typeof ui.imageViewer.requestFullscreen !== "function") {
      showToast("Полноэкранный режим недоступен");
      return;
    }
    try {
      const pending = ui.imageViewer.requestFullscreen();
      if (pending && typeof pending.catch === "function") {
        pending.catch(() => showToast("Полноэкранный режим недоступен"));
      }
    } catch (error) {
      showToast("Полноэкранный режим недоступен");
    }
  }

  function setupImageViewer() {
    if (ui.imageViewerClose) {
      ui.imageViewerClose.addEventListener("click", closeImageViewer);
    }
    if (ui.imageViewerFull) {
      ui.imageViewerFull.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleImageViewerFullscreen();
      });
    }
    if (ui.imageViewerRestore) {
      ui.imageViewerRestore.addEventListener("click", (event) => {
        event.stopPropagation();
        exitImageViewerFullscreen();
      });
    }
    if (ui.imageViewerSave) {
      ui.imageViewerSave.addEventListener("click", (event) => {
        event.stopPropagation();
        downloadChatImage(state.viewerImage || "");
      });
    }
    document.addEventListener("fullscreenchange", syncImageViewerFullscreen);
    if (ui.imageViewerStage) {
      ui.imageViewerStage.addEventListener("click", (event) => {
        if (event.target === ui.imageViewerStage) {
          closeImageViewer();
          return;
        }
        if (event.target === ui.imageViewerImg && ui.imageViewer) {
          ui.imageViewer.classList.toggle("is-zoomed");
        }
      });
    }
    document.addEventListener(
      "keydown",
      (event) => {
        if (event.key !== "Escape" || !state.viewerImage) {
          return;
        }
        event.preventDefault();
        event.stopPropagation();
        // Esc в полном экране сначала сворачивает его и просмотр не закрывает.
        if (document.fullscreenElement && document.fullscreenElement === ui.imageViewer) {
          exitImageViewerFullscreen();
          return;
        }
        closeImageViewer();
      },
      true
    );
  }

  // Картинка из буфера обмена (Win+Shift+S, «Копировать изображение» в браузере).
  function clipboardImageFile(event) {
    const data = event ? event.clipboardData : null;
    if (!data) {
      return null;
    }
    const items = data.items ? Array.from(data.items) : [];
    for (const item of items) {
      if (
        item &&
        item.kind === "file" &&
        String(item.type || "").indexOf("image/") === 0
      ) {
        const file = item.getAsFile ? item.getAsFile() : null;
        if (file) {
          return file;
        }
      }
    }
    const files = data.files ? Array.from(data.files) : [];
    for (const file of files) {
      if (file && String(file.type || "").indexOf("image/") === 0) {
        return file;
      }
    }
    return null;
  }

  function onChatImagePaste(event) {
    if (!event || event.defaultPrevented) {
      return;
    }
    const file = clipboardImageFile(event);
    if (!file) {
      return;
    }
    event.preventDefault();
    sendChatImage(file).catch(() => {
      /* ошибка уже показана */
    });
  }

  function updateChatBadge() {
    const visible = state.chatUnread > 0 && !state.chatOpen;
    if (ui.chatBadge) {
      ui.chatBadge.textContent = String(state.chatUnread);
      ui.chatBadge.hidden = !visible;
    }
    // Счётчик дублируется на кнопке панели управления: чат можно свернуть,
    // но о новых сообщениях должно быть видно всегда.
    if (ui.chatToggleBadge) {
      ui.chatToggleBadge.textContent =
        state.chatUnread > 99 ? "99+" : String(state.chatUnread);
      ui.chatToggleBadge.hidden = !visible;
    }
    if (ui.chatToggleBtn) {
      ui.chatToggleBtn.classList.toggle("is-unread", visible);
    }
  }

  function autoGrowChatInput() {
    if (!ui.chatInput) {
      return;
    }
    ui.chatInput.style.height = "auto";
    ui.chatInput.style.height = `${Math.min(120, ui.chatInput.scrollHeight || 40)}px`;
  }

  function setChatOpen(open, focusInput) {
    state.chatOpen = Boolean(open);
    if (ui.call) {
      ui.call.classList.toggle("chat-closed", !state.chatOpen);
    }
    if (ui.chatToggleBtn) {
      ui.chatToggleBtn.classList.toggle("is-active", state.chatOpen);
      ui.chatToggleBtn.title = state.chatOpen
        ? "Скрыть чат (C)"
        : "Показать чат (C)";
    }
    if (state.chatOpen) {
      state.chatUnread = 0;
      if (focusInput && ui.chatInput) {
        window.setTimeout(() => ui.chatInput.focus(), 30);
      }
    }
    updateChatBadge();
  }

  function toggleChatPanel() {
    setChatOpen(!state.chatOpen, !state.chatOpen);
  }

  // Узкое окно ПК: игры, кинозал и демонстрация экрана занимают почти всю
  // ширину, поэтому чат на время сворачивается. После закрытия панели он
  // возвращается — состояние запоминается в state.chatAutoCollapsed.
  function chatAutoCollapseActive() {
    if (!ui.call || state.mobile) {
      return false;
    }
    return window.innerWidth > 0 && window.innerWidth <= 1280;
  }

  function collapseChatForWorkspace() {
    if (!chatAutoCollapseActive() || !state.chatOpen) {
      return;
    }
    state.chatAutoCollapsed = true;
    setChatOpen(false);
  }

  function restoreChatAfterWorkspace() {
    if (!state.chatAutoCollapsed) {
      return;
    }
    state.chatAutoCollapsed = false;
    setChatOpen(true);
  }

  // Адаптив: на узких/сенсорных экранах чат — выдвижная панель,
  // а демонстрация экрана недоступна (браузеры телефонов не умеют getDisplayMedia).
  function updateResponsiveChrome() {
    const mobile = isMobileLayout();
    if (mobile !== state.mobile) {
      state.mobile = mobile;
      if (document.body) {
        document.body.classList.toggle("is-mobile", mobile);
      }
      if (mobile && state.chatOpen) {
        setChatOpen(false);
      }
    }
    if (ui.screenBtn) {
      const hide = mobile || !canShareScreen() || !roomHost();
      ui.screenBtn.hidden = hide;
      ui.screenBtn.setAttribute("aria-hidden", hide ? "true" : "false");
    }
    if (ui.lanBtn) {
      // Виртуальная LAN собрана под Windows: на телефоне тумблер не нужен,
      // а гостю в браузере недоступна сеть хоста.
      const hide = mobile || !roomHost();
      ui.lanBtn.hidden = hide;
      ui.lanBtn.setAttribute("aria-hidden", hide ? "true" : "false");
    }
    applyHomeQuickLayout();
  }

  function submitChatInput() {
    if (!ui.chatInput) {
      return;
    }
    const sent = sendChat(ui.chatInput.value);
    if (sent) {
      ui.chatInput.value = "";
      autoGrowChatInput();
    }
    ui.chatInput.focus();
  }
  // ------------------- Контекстное меню и копирование ---------------------- //
  const CHAT_COPY_LIMIT = 4000;

  function chatLineData(line) {
    if (!line) {
      return null;
    }
    const textEl = line.querySelector(".chat-text");
    const authorEl = line.querySelector(".chat-author");
    const timeEl = line.querySelector(".chat-time");
    const file = line.__chatFile || null;
    return {
      own: line.classList.contains("is-own"),
      author: authorEl ? authorEl.textContent.trim() : "",
      time: timeEl ? timeEl.textContent.trim() : "",
      text: textEl ? textEl.textContent : "",
      hasText: Boolean(textEl),
      file,
    };
  }

  function closeChatMenu() {
    if (!ui.chatMenu) {
      return;
    }
    ui.chatMenu.classList.remove("is-visible");
    ui.chatMenu.hidden = true;
  }

  async function handleChatMenuAction(action, data) {
    if (!data) {
      return;
    }
    if (action === "copy") {
      const value = String(data.text || "").slice(0, CHAT_COPY_LIMIT);
      const ok = await copyText(value);
      showToast(ok ? "Сообщение скопировано" : "Не удалось скопировать сообщение");
      return;
    }
    if (!data.file) {
      return;
    }
    if (action === "copy-name") {
      const ok = await copyText(data.file.name || "файл");
      showToast(ok ? "Название файла скопировано" : "Не удалось скопировать название");
      return;
    }
    if (action === "copy-link") {
      const ok = await copyText(data.file.url || "");
      showToast(ok ? "Ссылка на файл скопирована" : "Ссылка недоступна");
      return;
    }
    if (action === "download") {
      downloadSharedFile(data.file, Boolean(data.own));
    }
  }

  function chatMenuButton(action, label, hint, data) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "chat-menu-item";
    button.dataset.action = action;
    button.setAttribute("role", "menuitem");
    const title = document.createElement("span");
    title.className = "chat-menu-label";
    title.textContent = label;
    button.appendChild(title);
    if (hint) {
      const note = document.createElement("span");
      note.className = "chat-menu-hint";
      note.textContent = hint;
      button.appendChild(note);
    }
    button.addEventListener("click", () => {
      closeChatMenu();
      handleChatMenuAction(action, data).catch(() => {});
    });
    return button;
  }

  function openChatMenu(event, line) {
    if (!ui.chatMenu || !line) {
      return false;
    }
    const data = chatLineData(line);
    if (!data || (!data.hasText && !data.file)) {
      return false;
    }
    ui.chatMenu.textContent = "";
    if (data.hasText) {
      ui.chatMenu.appendChild(
        chatMenuButton("copy", "Копировать текст", "", data)
      );
    }
    if (data.file) {
      ui.chatMenu.appendChild(
        chatMenuButton("copy-name", "Копировать название", data.file.name || "", data)
      );
      ui.chatMenu.appendChild(
        chatMenuButton("copy-link", "Копировать ссылку", "", data)
      );
      ui.chatMenu.appendChild(
        chatMenuButton(
          "download",
          data.own ? "Открыть папку загрузок" : "Скачать файл",
          humanSize(data.file.size),
          data
        )
      );
    }
    ui.chatMenu.style.left = `${Math.max(8, event.clientX)}px`;
    ui.chatMenu.style.top = `${Math.max(8, event.clientY)}px`;
    ui.chatMenu.hidden = false;
    ui.chatMenu.classList.add("is-visible");
    const rect = ui.chatMenu.getBoundingClientRect();
    const left = Math.min(Math.max(8, event.clientX), window.innerWidth - rect.width - 8);
    const top = Math.min(Math.max(8, event.clientY), window.innerHeight - rect.height - 8);
    ui.chatMenu.style.left = `${Math.max(8, left)}px`;
    ui.chatMenu.style.top = `${Math.max(8, top)}px`;
    return true;
  }

  function setupChatMenu() {
    if (ui.chatLog) {
      ui.chatLog.addEventListener("contextmenu", (event) => {
        if (!state.inCall) {
          return;
        }
        const target = event.target;
        const line =
          target && target.closest ? target.closest(".chat-line") : null;
        if (!line) {
          return;
        }
        if (openChatMenu(event, line)) {
          event.preventDefault();
        }
      });
      ui.chatLog.addEventListener("scroll", closeChatMenu);
    }
    document.addEventListener(
      "pointerdown",
      (event) => {
        if (!ui.chatMenu || !ui.chatMenu.classList.contains("is-visible")) {
          return;
        }
        if (ui.chatMenu.contains(event.target)) {
          return;
        }
        closeChatMenu();
      },
      true
    );
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeChatMenu();
      }
    });
    window.addEventListener("blur", closeChatMenu);
    window.addEventListener("resize", closeChatMenu);
  }
  // ------------------ Меню правого клика в полях ввода --------------------- //
  // В окне программы (WebView2) нативное меню «Вставить» появлялось не всегда:
  // pywebview выключал выделение текста. Теперь выделение разрешено, а это меню
  // даёт одинаковые пункты в окне и в браузере и не мешает полям ввода.
  const INPUT_MENU_SELECTOR = [
    'input:not([type="checkbox"]):not([type="radio"]):not([type="range"])',
    'input:not([type="file"]):not([type="color"]):not([type="submit"]):not([type="button"])',
    "textarea",
    '[contenteditable=""]',
    '[contenteditable="true"]',
  ].join(", ");

  let inputMenuField = null;

  function inputMenuFieldOf(node) {
    if (!node || typeof node.closest !== "function") {
      return null;
    }
    const field = node.closest(INPUT_MENU_SELECTOR);
    if (!field || field.disabled) {
      return null;
    }
    return field;
  }

  function inputMenuLocked(field) {
    if (!field) {
      return true;
    }
    return Boolean(field.readOnly) || field.getAttribute("aria-readonly") === "true";
  }

  function inputMenuSelection(field) {
    if (!field) {
      return { start: 0, end: 0, text: "" };
    }
    const value = String(field.value == null ? "" : field.value);
    let start = value.length;
    let end = value.length;
    if (typeof field.selectionStart === "number") {
      start = field.selectionStart;
      end = typeof field.selectionEnd === "number" ? field.selectionEnd : start;
    }
    if (end < start) {
      end = start;
    }
    return { start: start, end: end, text: value.slice(start, end) };
  }

  function inputMenuFieldText(field) {
    if (!field) {
      return "";
    }
    if (typeof field.value === "string") {
      return field.value;
    }
    return String(field.textContent || "");
  }

  function inputMenuInsert(field, text) {
    const insert = String(text == null ? "" : text);
    if (!field || !insert) {
      return;
    }
    if (field.isContentEditable) {
      field.focus();
      try {
        document.execCommand("insertText", false, insert);
      } catch (error) {
        field.textContent = inputMenuFieldText(field) + insert;
      }
      field.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }
    const value = String(field.value == null ? "" : field.value);
    const range = inputMenuSelection(field);
    field.value = value.slice(0, range.start) + insert + value.slice(range.end);
    const caret = range.start + insert.length;
    field.focus();
    try {
      field.setSelectionRange(caret, caret);
    } catch (error) {
      /* поле без курсора (например, type=email) — позиция не важна */
    }
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function inputMenuClear(field) {
    if (!field || inputMenuLocked(field)) {
      return;
    }
    if (field.isContentEditable) {
      field.textContent = "";
    } else {
      field.value = "";
    }
    field.focus();
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function inputMenuRemoveSelection(field) {
    if (!field || field.isContentEditable) {
      return;
    }
    const value = String(field.value == null ? "" : field.value);
    const range = inputMenuSelection(field);
    field.value = value.slice(0, range.start) + value.slice(range.end);
    field.focus();
    try {
      field.setSelectionRange(range.start, range.start);
    } catch (error) {
      /* см. inputMenuInsert */
    }
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function inputMenuButton(label, action, hint) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "chat-menu-item";
    button.dataset.inputAction = action;
    button.setAttribute("role", "menuitem");
    const title = document.createElement("span");
    title.className = "chat-menu-label";
    title.textContent = label;
    button.appendChild(title);
    if (hint) {
      const note = document.createElement("span");
      note.className = "chat-menu-hint";
      note.textContent = hint;
      button.appendChild(note);
    }
    return button;
  }

  function closeInputMenu() {
    inputMenuField = null;
    if (!ui.inputMenu) {
      return;
    }
    ui.inputMenu.classList.remove("is-visible");
    ui.inputMenu.hidden = true;
    ui.inputMenu.textContent = "";
  }

  function openInputMenu(event, field) {
    if (!ui.inputMenu || !field) {
      return false;
    }
    const locked = inputMenuLocked(field);
    const selected = inputMenuSelection(field).text;
    const filled = Boolean(inputMenuFieldText(field).trim());
    inputMenuField = field;
    ui.inputMenu.textContent = "";
    if (!locked) {
      ui.inputMenu.appendChild(inputMenuButton("Вставить", "paste", "Ctrl+V"));
    }
    if (selected) {
      ui.inputMenu.appendChild(inputMenuButton("Копировать", "copy", "Ctrl+C"));
      if (!locked) {
        ui.inputMenu.appendChild(inputMenuButton("Вырезать", "cut", "Ctrl+X"));
      }
    }
    if (filled && !locked) {
      ui.inputMenu.appendChild(inputMenuButton("Очистить", "clear"));
    }
    if (!ui.inputMenu.childNodes.length) {
      inputMenuField = null;
      return false;
    }
    ui.inputMenu.style.left = Math.max(8, event.clientX) + "px";
    ui.inputMenu.style.top = Math.max(8, event.clientY) + "px";
    ui.inputMenu.hidden = false;
    ui.inputMenu.classList.add("is-visible");
    const rect = ui.inputMenu.getBoundingClientRect();
    const left = Math.min(Math.max(8, event.clientX), window.innerWidth - rect.width - 8);
    const top = Math.min(Math.max(8, event.clientY), window.innerHeight - rect.height - 8);
    ui.inputMenu.style.left = Math.max(8, left) + "px";
    ui.inputMenu.style.top = Math.max(8, top) + "px";
    return true;
  }

  async function inputMenuReadClipboard() {
    try {
      if (navigator.clipboard && navigator.clipboard.readText) {
        return await navigator.clipboard.readText();
      }
    } catch (error) {
      return null;
    }
    return null;
  }

  async function runInputMenuAction(action) {
    const field = inputMenuField;
    if (!field) {
      return;
    }
    const range = inputMenuSelection(field);
    if (action === "paste") {
      const text = await inputMenuReadClipboard();
      if (text == null) {
        showToast("Не удалось прочитать буфер обмена — нажмите Ctrl+V");
        return;
      }
      inputMenuInsert(field, text);
      return;
    }
    if (action === "copy") {
      const ok = await copyText(range.text);
      showToast(ok ? "Скопировано" : "Нечего копировать");
      return;
    }
    if (action === "cut") {
      const ok = await copyText(range.text);
      if (ok) {
        inputMenuRemoveSelection(field);
      }
      showToast(ok ? "Вырезано" : "Нечего вырезать");
      return;
    }
    if (action === "clear") {
      inputMenuClear(field);
    }
  }

  function setupInputMenu() {
    if (!ui.inputMenu) {
      return;
    }
    // Смартфон: долгое нажатие на поле открывает системное меню Android
    // («Вставить», «Вырезать», «Копировать»). Своё меню на телефоне его только
    // перекрывает, а буфер обмена из WebView читается через раз, поэтому в
    // оболочке APK и в мобильной раскладке меню не подключается.
    if (state.mobile || state.androidShell) {
      return;
    }
    document.addEventListener(
      "contextmenu",
      (event) => {
        if (state.mobile || state.androidShell) {
          return;
        }
        const field = inputMenuFieldOf(event.target);
        if (!field) {
          return;
        }
        if (openInputMenu(event, field)) {
          event.preventDefault();
        }
      },
      true
    );
    // Клик по пункту не должен снимать выделение в поле раньше времени.
    ui.inputMenu.addEventListener("pointerdown", (event) => {
      event.preventDefault();
    });
    ui.inputMenu.addEventListener("click", (event) => {
      const button = event.target.closest("[data-input-action]");
      if (!button) {
        return;
      }
      const action = button.dataset.inputAction;
      runInputMenuAction(action)
        .catch(() => {})
        .then(() => {
          closeInputMenu();
        });
    });
    document.addEventListener(
      "pointerdown",
      (event) => {
        if (!ui.inputMenu || !ui.inputMenu.classList.contains("is-visible")) {
          return;
        }
        if (ui.inputMenu.contains(event.target)) {
          return;
        }
        closeInputMenu();
      },
      true
    );
    document.addEventListener("scroll", closeInputMenu, true);
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        closeInputMenu();
      }
    });
    window.addEventListener("blur", closeInputMenu);
    window.addEventListener("resize", closeInputMenu);
  }

  // --------------------- Перетаскивание файлов в чат ----------------------- //
  const DROP_FILES_MAX = 5;
  // Предел 512 МБ остаётся для перетаскивания в браузере/на смартфоне: файл
  // держится в памяти страницы целиком, поэтому слишком большой лучше не
  // тащить, а выбрать через скрепку. В окне программы перетащенные файлы
  // регистрируются по исходному пути на диске и лимита не имеют.
  const DROP_FILE_LIMIT = 512 * 1024 * 1024;
  const DROP_FILE_HINT =
    "Перетаскивание файлов больше 512 МБ запрещено — выберите файл через кнопку скрепки в чате";
  // pywebview заполняет пути в Python чуть позже JS-события drop, поэтому
  // буфер опрашивается несколько раз с короткой паузой.
  const DROP_NATIVE_TRIES = 8;
  const DROP_NATIVE_DELAY = 40;

  function draggingFiles(event) {
    const dt = event.dataTransfer;
    if (!dt) {
      return false;
    }
    const types = Array.from(dt.types || []);
    return types.indexOf("Files") >= 0;
  }

  function dragFileList(event) {
    const dt = event.dataTransfer;
    if (!dt) {
      return [];
    }
    const files = Array.from(dt.files || []);
    if (files.length) {
      return files;
    }
    const picked = [];
    const items = Array.from(dt.items || []);
    for (const item of items) {
      if (item.kind !== "file") {
        continue;
      }
      const file = item.getAsFile ? item.getAsFile() : null;
      if (file) {
        picked.push(file);
      }
    }
    return picked;
  }

  function setDropActive(active) {
    if (!ui.chatDrop) {
      return;
    }
    const visible = Boolean(active) && state.inCall;
    ui.chatDrop.classList.toggle("is-visible", visible);
    ui.chatDrop.setAttribute("aria-hidden", visible ? "false" : "true");
  }

  async function sendDroppedFiles(files) {
    const list = (files || []).filter(Boolean);
    if (!list.length) {
      return;
    }
    if (!state.inCall) {
      showToast("Файлами можно делиться внутри звонка");
      return;
    }
    const accepted = list.slice(0, DROP_FILES_MAX);
    if (list.length > DROP_FILES_MAX) {
      showToast(`За один раз можно отправить не больше ${DROP_FILES_MAX} файлов`);
    }
    if (!state.chatOpen) {
      setChatOpen(true, false);
    }
    const counter = () =>
      ui.chatLog ? ui.chatLog.querySelectorAll(".chat-line.is-file").length : 0;
    const before = counter();
    // Файлы больше лимита не отправляются вовсе: в браузере они держатся в
    // памяти страницы целиком, поэтому слишком большой файл не тащим.
    const allowed = [];
    for (const file of accepted) {
      const size = Number(file.size) || 0;
      if (size > DROP_FILE_LIMIT) {
        showToast(DROP_FILE_HINT);
        continue;
      }
      allowed.push(file);
    }
    if (!allowed.length) {
      return;
    }
    for (const file of allowed) {
      if (chatImageMimeOf(file.name, file.type)) {
        // Картинка показывается превью в чате и живёт только в памяти
        // комнаты (последние CHAT_IMAGE_LIMIT штук), на диск не копируется.
        const sent = await sendChatImage(file);
        if (sent) {
          continue;
        }
      }
      await shareBrowserFile(file);
    }
    const added = Math.max(0, counter() - before);
    if (added > 0) {
      showToast(added === 1 ? "Файл отправлен в чат" : `Отправлено файлов: ${added}`);
    }
  }

  // Пути файлов из нативного drop окна pywebview (main.py: DesktopApi).
  // В обычном браузере и на смартфоне метода нет — вернётся пустой массив.
  async function consumeNativeDroppedPaths(api) {
    for (let attempt = 0; attempt < DROP_NATIVE_TRIES; attempt += 1) {
      let paths = null;
      try {
        paths = await api.consume_dropped_paths();
      } catch (error) {
        return [];
      }
      const list = (Array.isArray(paths) ? paths : [])
        .map((item) => String(item || "").trim())
        .filter(Boolean);
      if (list.length) {
        return list;
      }
      if (attempt + 1 < DROP_NATIVE_TRIES) {
        await new Promise((resolve) =>
          window.setTimeout(resolve, DROP_NATIVE_DELAY)
        );
      }
    }
    return [];
  }

  // Отправка перетащенных файлов по исходным путям на диске: файл не
  // копируется в uploads, поэтому лимит 512 МБ здесь не действует.
  async function sendDroppedPaths(paths) {
    const list = (paths || []).filter(Boolean);
    if (!list.length) {
      return false;
    }
    if (!state.inCall) {
      showToast("Файлами можно делиться внутри звонка");
      return true;
    }
    const accepted = list.slice(0, DROP_FILES_MAX);
    if (list.length > DROP_FILES_MAX) {
      showToast(`За один раз можно отправить не больше ${DROP_FILES_MAX} файлов`);
    }
    if (!state.chatOpen) {
      setChatOpen(true, false);
    }
    const counter = () =>
      ui.chatLog ? ui.chatLog.querySelectorAll(".chat-line.is-file").length : 0;
    const before = counter();
    for (const path of accepted) {
      await sharePathOrImage(path);
    }
    const added = Math.max(0, counter() - before);
    if (added > 0) {
      showToast(added === 1 ? "Файл отправлен в чат" : `Отправлено файлов: ${added}`);
    }
    return true;
  }

  // Запасной путь для браузера: файл уходит на сервер в uploads с лимитом.
  function dropBrowserFiles(files) {
    if (!files.length) {
      // WebView2 иногда не отдаёт dataTransfer.files (например, файл
      // перетащен из окна проводника с другими правами): без подсказки это
      // выглядело как «программа отказывается принимать файлы».
      showToast(
        "Не удалось прочитать перетащенный файл — выберите его через скрепку в чате"
      );
      return;
    }
    // Файл больше лимита даже не начинает загружаться: иначе пользователь
    // ждёт передачу, которой не будет (сервер всё равно ответит 413).
    const tooBig = files.some(
      (file) => (Number(file && file.size) || 0) > DROP_FILE_LIMIT
    );
    if (tooBig) {
      showToast(DROP_FILE_HINT);
      const small = files.filter(
        (file) => (Number(file && file.size) || 0) <= DROP_FILE_LIMIT
      );
      if (!small.length) {
        return;
      }
      sendDroppedFiles(small).catch((error) => {
        showToast(
          `Не удалось отправить файл: ${(error && error.message) || "ошибка"}`
        );
      });
      return;
    }
    sendDroppedFiles(files).catch((error) => {
      showToast(
        `Не удалось отправить файл: ${(error && error.message) || "ошибка"}`
      );
    });
  }

  function setupChatDrop() {
    let depth = 0;
    const reset = () => {
      depth = 0;
      setDropActive(false);
    };
    document.addEventListener("dragenter", (event) => {
      if (!draggingFiles(event)) {
        return;
      }
      event.preventDefault();
      depth += 1;
      setDropActive(true);
    });
    document.addEventListener("dragover", (event) => {
      if (!draggingFiles(event)) {
        return;
      }
      event.preventDefault();
      if (event.dataTransfer) {
        event.dataTransfer.dropEffect = "copy";
      }
      setDropActive(true);
    });
    document.addEventListener("dragleave", (event) => {
      if (!depth) {
        return;
      }
      depth = Math.max(0, depth - 1);
      if (!depth) {
        setDropActive(false);
      }
    });
    document.addEventListener("drop", (event) => {
      if (!draggingFiles(event) && !depth) {
        return;
      }
      // Окно не должно открывать перетащенный файл само (default браузера).
      event.preventDefault();
      event.stopPropagation();
      const files = dragFileList(event);
      reset();
      const api = desktopApi();
      if (api && typeof api.consume_dropped_paths === "function") {
        // Окно программы: main.py запоминает реальные пути файлов, поэтому
        // регистрируем их напрямую — без копии в uploads и без лимита 512 МБ.
        consumeNativeDroppedPaths(api)
          .then((paths) => {
            if (paths.length) {
              return sendDroppedPaths(paths);
            }
            // Пути не пришли (старый pywebview или другой движок) — обычная
            // отправка файлов через сервер, как в браузере.
            dropBrowserFiles(files);
            return false;
          })
          .catch((error) => {
            showToast(
              `Не удалось отправить файл: ${(error && error.message) || "ошибка"}`
            );
          });
        return;
      }
      dropBrowserFiles(files);
    });
    document.addEventListener("dragend", reset);
    window.addEventListener("blur", reset);
  }
  // -------------------------- Раздача файлов с диска ------------------------ //
  function normalizePickedPath(value) {
    if (!value) {
      return "";
    }
    if (typeof value === "string") {
      return value.trim();
    }
    if (Array.isArray(value)) {
      for (const item of value) {
        const found = normalizePickedPath(item);
        if (found) {
          return found;
        }
      }
      return "";
    }
    if (typeof value === "object") {
      for (const key of ["path", "Path", "filename", "file"]) {
        if (typeof value[key] === "string" && value[key]) {
          return value[key].trim();
        }
      }
    }
    return "";
  }

  // Адрес сервера комнаты из WebSocket-подключения. Раньше ссылки на файлы
  // собирались «по адресу приглашения» (UPnP, IPv6, LAN) и указывали на чужую
  // машину или порт — отсюда HTTP 404 при скачивании.
  function baseFromWsUrl(url) {
    const match = /^(wss?):\/\/([^/?#]+)/i.exec(String(url || "").trim());
    if (!match) {
      return String(window.location.origin || "");
    }
    return `${match[1].toLowerCase() === "wss" ? "https" : "http"}://${match[2]}`;
  }

  function roomBase() {
    return String(state.roomBase || window.location.origin || "").replace(/\/+$/, "");
  }

  // Любой путь файла превращается в абсолютный адрес сервера комнаты.
  function roomUrl(path) {
    const value = String(path || "").trim();
    if (!value) {
      return "";
    }
    if (/^https?:\/\//i.test(value)) {
      return value;
    }
    return roomBase() + (value.startsWith("/") ? value : `/${value}`);
  }

  // Ссылка на файл комнаты: content — скачивание, stream — просмотр в кинозале.
  function fileUrl(fileId, mode) {
    const id = String(fileId || "").trim();
    if (!id) {
      return "";
    }
    const kind = mode === "stream" ? "stream" : "content";
    return roomUrl(`/api/files/${encodeURIComponent(id)}/${kind}`);
  }

  function shareHost() {
    const upnp = state.upnp || {};
    if (upnpActive(upnp)) {
      return String(upnp.publicIp || "").trim();
    }
    // Адрес ссылки на файлы совпадает с адресом приглашения: при «сером»
    // IPv4 это IPv6 (раздатчик тоже слушает [::]).
    const address = String(inviteAddress() || "");
    if (!address) {
      return "";
    }
    const cut = address.lastIndexOf(":");
    return hostFromUrl(cut > 0 ? address.slice(0, cut) : address);
  }

  async function refreshShareInfo() {
    try {
      const response = await fetch("/api/files", { cache: "no-store" });
      if (!response.ok) {
        return null;
      }
      const data = await response.json();
      state.sharePort = Number(data && data.sharePort) || 0;
      state.roomPort = Number(data && data.roomPort) || state.roomPort;
      state.sharedFiles = Array.isArray(data && data.files) ? data.files : [];
      return data;
    } catch (error) {
      return null;
    }
  }

  function buildShareUrl(fileId) {
    const url = fileUrl(fileId, "content");
    if (url) {
      return url;
    }
    // Устаревший путь: мини-раздатчик 8001 (только если сервер комнаты
    // почему-то ещё не ответил адресом).
    const host = shareHost();
    if (!host || !state.sharePort || !fileId) {
      return "";
    }
    return `https://${hostForUrl(host)}:${state.sharePort}/download/${encodeURIComponent(fileId)}`;
  }

  // Локальные адреса этого компьютера. Сервер комнаты использует их, когда
  // внешний IP участника совпал с адресом роутера хоста: запрос по такому
  // адресу вернулся бы на тот же сервер, и файл «висел» бы до таймаута.
  function localShareHosts() {
    const network = state.network || {};
    const ips = Array.isArray(network.ips) ? network.ips : [];
    const tunnel = tunnelProxyIps();
    const hosts = [];
    ips.forEach((raw) => {
      const value = String(raw || "").trim();
      if (!value || hosts.includes(value)) {
        return;
      }
      if (tunnel.includes(value)) {
        return;
      }
      hosts.push(value);
    });
    return hosts;
  }

  // Сообщаем комнате свои адреса (hello): сервер запоминает их для файлов.
  function announceOwnHosts() {
    if (!state.inCall) {
      return false;
    }
    if (!state.ws || state.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    const hosts = localShareHosts();
    if (!hosts.length) {
      return false;
    }
    return sendSignal({ type: "hello", name: state.name, hosts, avatar: avatarWireValue() });
  }

  // Порт своего сервера комнаты. Окно программы берёт его из /api/files, а
  // гость, открывший страницу в браузере, не объявляет ничего: этот адрес —
  // сервер хоста, и называть его своим нельзя.
  function ownRoomPort() {
    if (!desktopApi()) {
      // Приложение для смартфона держит собственный сервер (его порт виден в
      // адресе страницы): файлы оттуда забирают через /api/files/<id>/content
      // по этому порту. Отдельного раздатчика файлов в APK нет, поэтому порт
      // прежнего мини-сервера остаётся нулевым.
      if (!state.androidShell) {
        return 0;
      }
      const fromLocation = Number(window.location && window.location.port) || 0;
      if (fromLocation > 0 && fromLocation < 65536) {
        return fromLocation;
      }
      return window.location && window.location.protocol === "https:" ? 443 : 80;
    }
    const known = Number(state.roomPort) || 0;
    if (known) {
      return known;
    }
    const fromLocation = Number(window.location && window.location.port) || 0;
    if (fromLocation) {
      return fromLocation;
    }
    return window.location && window.location.protocol === "https:" ? 443 : 80;
  }

  // Протокол своего сервера комнаты. Окно программы работает по https с
  // самоподписанным сертификатом, у приложения для смартфона сертификата нет:
  // его сервер слушает обычный http. Схема уходит в объявление файла, иначе
  // участники стучались бы к телефону по https и получали отказ TLS.
  function ownFileScheme() {
    return state.androidShell ? "http" : "https";
  }

  // Файл кинозала объявляется комнате так же, как файл чата: сервер
  // запоминает владельца и порт его сервера, иначе зрители получают 404
  // на /api/files/<id>/stream — фильм с локального диска не открывался.
  function announceCinemaFile(entry) {
    const fileId = String((entry && entry.fileId) || "").trim();
    if (!fileId) {
      return false;
    }
    return sendSignal({
      type: "file",
      fileId,
      name: String((entry && entry.name) || "video"),
      size: Number((entry && entry.size) || 0),
      kind: "cinema",
      port: Number(state.sharePort) || 0,
      roomPort: ownRoomPort(),
      scheme: ownFileScheme(),
      hosts: localShareHosts(),
      // Резерв для закрытых портов: файл можно забрать через WS комнаты.
      tunnel: true,
    });
  }

  function broadcastFile(file) {
    if (!state.inCall) {
      showToast("Файлами можно делиться внутри звонка");
      return false;
    }
    // Отдельный раздатчик файлов есть только в окне программы. В приложении
    // для смартфона его нет (sharePort = 0), но файл всё равно заберут через
    // сервер комнаты — поэтому достаточно собственного порта комнаты.
    if (!Number(state.sharePort) && !ownRoomPort()) {
      showToast("Файловый сервер ещё не готов — повторите через секунду");
      return false;
    }
    // Сервер комнаты сам собирает ссылку (/api/files/<id>/content), поэтому
    // адрес отправителя в сообщение не попадает: порт и LAN-адреса нужны
    // только ему, чтобы забрать файл у владельца без петли NAT.
    const sent = sendSignal({
      type: "file",
      fileId: file.fileId,
      name: file.name,
      size: file.size,
      kind: file.kind || "chat",
      port: Number(state.sharePort) || 0,
      roomPort: ownRoomPort(),
      scheme: ownFileScheme(),
      hosts: localShareHosts(),
      // Резерв для закрытых портов: файл можно забрать через WS комнаты.
      tunnel: true,
    });
    appendChatLine({ own: true, author: state.name, file, ts: Date.now() });
    setChatStatus(sent ? "" : "Файл зарегистрирован, но связь с комнатой отсутствует");
    return sent;
  }

  async function shareFileFromDisk(path, name) {
    if (!path) {
      return false;
    }
    setChatStatus("Регистрирую файл…");
    let payload = null;
    try {
      const response = await fetch("/api/files/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path, name: name || "" }),
      });
      payload = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error((payload && payload.detail) || `HTTP ${response.status}`);
      }
    } catch (error) {
      setChatStatus("");
      showToast(
        `Не удалось поделиться файлом: ${(error && error.message) || "ошибка"}`
      );
      return false;
    }
    setChatStatus("");
    state.sharePort = Number(payload && payload.sharePort) || state.sharePort;
    state.roomPort = Number(payload && payload.roomPort) || state.roomPort;
    const url = buildShareUrl(payload.fileId);
    if (!url) {
      showToast("Сервер комнаты не выдал ссылку на файл");
      return false;
    }
    return broadcastFile({
      fileId: payload.fileId,
      name: payload.name,
      size: payload.size,
      kind: "chat",
      url,
    });
  }
  // Файл с диска (перетаскивание в окне программы, скрепка): картинка
  // становится превью в чате, всё остальное уходит обычным файлом.
  async function sharePathOrImage(path) {
    const target = String(path || "").trim();
    if (!target) {
      return false;
    }
    if (chatImageMimeOf(target, "")) {
      const sent = await sendChatImageFromPath(target);
      if (sent) {
        return true;
      }
    }
    return shareFileFromDisk(target, "");
  }
  async function pickAndShareFile() {
    if (!state.inCall) {
      showToast("Файлами можно делиться внутри звонка");
      return;
    }
    const api = desktopApi();
    if (api && typeof api.pick_file === "function") {
      let picked = null;
      try {
        picked = await api.pick_file();
      } catch (error) {
        picked = null;
      }
      const path = normalizePickedPath(picked);
      if (!path) {
        return;
      }
      await sharePathOrImage(path);
      return;
    }
    if (ui.fileInput) {
      ui.fileInput.click();
    } else {
      showToast("Выбор файлов недоступен в этом окне");
    }
  }

  // Номер передачи для файла из памяти страницы: тот же формат, что и у
  // secrets.token_urlsafe(32) на сервере (FILE_ID_RE: 20–64 символа).
  function newShareFileId() {
    const bytes = new Uint8Array(24);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
      window.crypto.getRandomValues(bytes);
    } else {
      for (let index = 0; index < bytes.length; index += 1) {
        bytes[index] = Math.floor(Math.random() * 256);
      }
    }
    let text = "";
    bytes.forEach((value) => {
      text += String.fromCharCode(value);
    });
    return window
      .btoa(text)
      .replace(/\+/g, "-")
      .replace(/\//g, "_")
      .replace(/=+$/, "");
  }

  // Файл из браузера или смартфона: на диск хоста он НЕ загружается.
  // Байты остаются в памяти этой страницы, а получатель забирает их кусками
  // через WS-туннель (file_need) в момент, когда нажал «Скачать». Пока окно
  // отправителя открыто, файл доступен; закрыли окно — нужна повторная отправка.
  async function shareBrowserFile(file) {
    if (!file) {
      return false;
    }
    if (!state.inCall) {
      showToast("Файлами можно делиться внутри звонка");
      return false;
    }
    const total = Number(file.size) || 0;
    const name = String(file.name || "file");
    const fileId = newShareFileId();
    rememberShareBlob(fileId, file);
    setChatStatus(`Готовлю ${name} к отправке…`);
    const sent = sendSignal({
      type: "file",
      fileId,
      name,
      size: total,
      kind: "chat",
      port: 0,
      roomPort: 0,
      scheme: ownFileScheme(),
      hosts: [],
      // Сервер запомнит владельца и заберёт куски через WS-туннель.
      tunnel: true,
    });
    setChatStatus("");
    if (!sent) {
      fileTunnelBlobs.delete(fileId);
      showToast("Файл готов, но связь с комнатой отсутствует");
      return false;
    }
    appendChatLine({
      own: true,
      author: state.name,
      ts: Date.now(),
      file: {
        fileId,
        name,
        size: total,
        url: fileUrl(fileId, "content"),
        kind: "chat",
      },
    });
    return true;
  }
  // -------------------------------- Баны ------------------------------------ //
  // Список банов видит только хост комнаты (сервер отдаёт его лишь локальному
  // клиенту). Гость после разбана может подключиться снова сразу же.
  function updateHostBadges() {
    if (ui.localHostBadge) {
      // Свой бейдж — только у настоящего создателя комнаты (hostId с сервера).
      ui.localHostBadge.hidden = !(
        state.isHost && (!state.hostId || state.hostId === state.peerId)
      );
    }
    state.peers.forEach((peer) => {
      const isHostPeer = Boolean(state.hostId) && state.hostId === peer.id;
      if (peer.card) {
        peer.card.classList.toggle("is-host", isHostPeer);
      }
      if (peer.hostBadge) {
        peer.hostBadge.hidden = !isHostPeer;
      }
    });
    syncEmailRoomButton();
  }

  function updateBansUi() {
    const canSee = Boolean(state.isHost && state.inCall);
    if (ui.bansBtn) {
      ui.bansBtn.hidden = !canSee;
    }
    if (ui.bansCount) {
      const count = state.bans.length;
      ui.bansCount.hidden = !count;
      ui.bansCount.textContent = String(count);
    }
    if (!canSee) {
      closeBansModal();
    }
  }

  async function refreshBans(silent) {
    if (!state.isHost || !state.inCall) {
      state.bans = [];
      updateBansUi();
      return;
    }
    try {
      const response = await fetch("/api/bans", { cache: "no-store" });
      if (!response.ok) {
        throw new Error("HTTP " + response.status);
      }
      const data = await response.json();
      state.bans = Array.isArray(data && data.banned) ? data.banned : [];
      updateBansUi();
      renderBans();
    } catch (error) {
      if (!silent) {
        showToast("Не удалось получить список банов");
      }
    }
  }

  function banTimeLeft(seconds) {
    const total = Math.max(0, Math.round(Number(seconds) || 0));
    if (total >= 3600) {
      return `${Math.floor(total / 3600)} ч ${Math.round((total % 3600) / 60)} мин`;
    }
    if (total >= 60) {
      return `${Math.ceil(total / 60)} мин`;
    }
    return `${total} с`;
  }

  function renderBans() {
    if (!ui.bansList) {
      return;
    }
    ui.bansList.innerHTML = "";
    const items = Array.isArray(state.bans) ? state.bans : [];
    if (ui.bansEmpty) {
      ui.bansEmpty.hidden = items.length > 0;
    }
    items.forEach((item) => {
      const row = document.createElement("li");
      row.className = "bans-item";
      row.dataset.ip = String(item.ip || "");

      const who = document.createElement("div");
      who.className = "bans-who";
      const name = document.createElement("span");
      name.className = "bans-name";
      name.textContent = cleanName(item.name) || "Участник";
      const ip = document.createElement("code");
      ip.className = "bans-ip";
      ip.textContent = String(item.ip || "—");
      who.appendChild(name);
      who.appendChild(ip);

      const left = document.createElement("span");
      left.className = "bans-left";
      left.textContent = banTimeLeft(item.seconds);

      const button = document.createElement("button");
      button.className = "btn ghost tiny bans-unban";
      button.type = "button";
      button.textContent = "Разбанить";
      button.addEventListener("click", () => {
        unbanIp(String(item.ip || ""), button);
      });

      row.appendChild(who);
      row.appendChild(left);
      row.appendChild(button);
      ui.bansList.appendChild(row);
    });
  }

  async function unbanIp(ip, button) {
    if (!ip) {
      return;
    }
    if (button) {
      button.disabled = true;
    }
    try {
      const response = await fetch("/api/bans/unban", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ip }),
      });
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      if (!response.ok) {
        throw new Error((data && data.detail) || "HTTP " + response.status);
      }
      state.bans = Array.isArray(data && data.banned) ? data.banned : [];
      updateBansUi();
      renderBans();
      showToast(`IP ${ip} разбанен — участник может вернуться`);
    } catch (error) {
      showToast(error.message || "Не удалось разбанить IP");
    } finally {
      if (button) {
        button.disabled = false;
      }
    }
  }

  function openBansModal() {
    if (!state.isHost || !state.inCall) {
      return;
    }
    state.bansOpen = true;
    renderBans();
    if (ui.bansModal) {
      ui.bansModal.hidden = false;
      ui.bansModal.classList.add("is-visible");
    }
    refreshBans(false);
  }

  function closeBansModal() {
    state.bansOpen = false;
    if (!ui.bansModal) {
      return;
    }
    ui.bansModal.classList.remove("is-visible");
    ui.bansModal.hidden = true;
  }

  // ------------------------- Блок «Сетевые серверы (STUN)» ----------------- //
  function setupStun() {
    if (!(state.stunServers || []).length) {
      // Список из localStorage доступен сразу: iceServers заполняется ещё до
      // ответа сервера, поэтому RTCPeerConnection создаётся с пулом STUN.
      const stored = readStoredStunServers();
      state.stunServers = stored.length ? stored : [...DEFAULT_STUN_SERVERS];
    }
    applyIceServers();
    if (ui.stunAddBtn) {
      ui.stunAddBtn.addEventListener("click", addStunServer);
    }
    if (ui.stunResetBtn) {
      ui.stunResetBtn.addEventListener("click", resetStunServers);
    }
    if (ui.stunInput) {
      ui.stunInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          addStunServer();
        }
      });
    }
    renderStunServers();
  }

  function setupBans() {
    if (ui.bansBtn) {
      ui.bansBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        if (state.bansOpen) {
          closeBansModal();
        } else {
          openBansModal();
        }
      });
    }
    if (ui.bansCloseBtn) {
      ui.bansCloseBtn.addEventListener("click", closeBansModal);
    }
    if (ui.bansModal) {
      ui.bansModal.addEventListener("click", (event) => {
        if (event.target === ui.bansModal) {
          closeBansModal();
        }
      });
    }
  }

  // --------------------------- Виртуальная LAN ------------------------------ //
  // wireguard.exe ищется автоматически (ручной путь, lan_modules, PATH, реестр,
  // Program Files). Если клиент WireGuard не найден, модалка предлагает указать
  // файл вручную. Хост поднимает сервер WireGuard 10.10.0.1 и выдаёт участникам
  // готовые конфиги с адресами 10.10.0.2, 10.10.0.3 и т.д. Отдельный wintun.dll
  // не нужен: официальный клиент разворачивает драйвер адаптера сам.
  const LAN_HINT =
    "Для работы виртуальной локальной сети установите официальный клиент " +
    "WireGuard для Windows (или укажите путь к wireguard.exe вручную), " +
    "после чего нажмите переключатель заново.";

  async function lanApi(path, method, body) {
    const options = { method: method || "GET", cache: "no-store" };
    if (body !== undefined && body !== null) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const response = await fetch("/api/lan" + path, options);
    let data = null;
    try {
      data = await response.json();
    } catch (error) {
      data = null;
    }
    if (!response.ok) {
      const detail =
        data && typeof data.detail === "string"
          ? data.detail
          : "HTTP " + response.status;
      throw new Error(detail);
    }
    return data;
  }

  function lanStatusOf(data) {
    if (data && data.status && typeof data.status === "object") {
      return data.status;
    }
    return data || {};
  }

  function mergeLanInfo(data) {
    // Статус этого компьютера (/api/lan/status) не содержит состояния комнаты:
    // room приходит только от хоста (welcome и lan_state) и его нельзя затирать,
    // иначе участник видит «хост не включил LAN», хотя сеть включена.
    const next = Object.assign({}, state.lanInfo || {}, data || {});
    const room = data && data.room !== undefined
      ? data.room
      : state.lanInfo && state.lanInfo.room;
    if (room !== undefined) {
      next.room = room;
    }
    state.lanInfo = next;
    return next;
  }

  function renderLanExe(exe) {
    if (!ui.lanExePath) {
      return;
    }
    const path = String((exe && exe.path) || "");
    const source = String((exe && exe.source) || "").trim();
    ui.lanExePath.textContent = path ? (source ? path + " (" + source + ")" : path) : "не найден";
    ui.lanExePath.title = path || "";
  }

  function showLanError(text) {
    if (!ui.lanError) {
      return;
    }
    ui.lanError.textContent = text || LAN_HINT;
    ui.lanError.hidden = false;
  }

  function hideLanError() {
    if (!ui.lanError) {
      return;
    }
    ui.lanError.hidden = true;
    ui.lanError.textContent = "";
  }

  // Диагностика UDP-моста: без этих счётчиков нельзя понять, хост не отправил
  // анонс лобби или участник не смог впрыснуть его в свою сеть.
  function renderLanRelay(relay) {
    if (!ui.lanRelay) {
      return;
    }
    const data = relay && typeof relay === "object" ? relay : {};
    const mode = String(data.mode || "").trim();
    if (!mode) {
      ui.lanRelay.textContent = "не запущен";
      ui.lanRelay.title = data.error ? String(data.error) : "";
      return;
    }
    const peers = Array.isArray(data.peers) ? data.peers.map(String) : [];
    const targets = Array.isArray(data.broadcastTargets)
      ? data.broadcastTargets.map(String)
      : [];
    const parts = [
      mode,
      "поймано " + (Number(data.captured) || 0),
      "отправлено " + (Number(data.forwarded) || 0),
      "принято " + (Number(data.received) || 0),
      "впрыснуто " + (Number(data.injected) || 0),
      "транзит " + (Number(data.transited) || 0),
      "ошибок " + (Number(data.errors) || 0),
    ];
    if (Number(data.noPeers) > 0) {
      parts.push("без адресов " + Number(data.noPeers));
    }
    if (data.reinject) {
      parts.push("дубль-broadcast");
    }
    if (peers.length) {
      parts.push("цели: " + peers.join(", "));
    } else {
      parts.push("цели: нет");
    }
    if (targets.length) {
      parts.push("broadcast: " + targets.join(", "));
    }
    ui.lanRelay.textContent = parts.join(" · ");
    ui.lanRelay.title = [
      "режим: " + mode,
      "портов: " + (Number(data.ports) || 0),
      data.error ? "ошибка: " + String(data.error) : "",
    ]
      .filter(Boolean)
      .join("; ");
  }

  function openLanModal(data) {
    const status = lanStatusOf(data);
    mergeLanInfo(status);
    const modules =
      (data && data.modules) || (status && status.modules) || { files: [] };
    renderLanExe((data && data.exe) || modules.exe || status.exe);
    renderLanRelay(status && status.relay);
    hideLanError();
    if (ui.lanModal) {
      ui.lanModal.hidden = false;
      ui.lanModal.classList.add("is-visible");
    }
  }

  function closeLanModal() {
    if (!ui.lanModal) {
      return;
    }
    ui.lanModal.classList.remove("is-visible");
    ui.lanModal.hidden = true;
  }

  function updatePeerLan(peer) {
    if (!peer || !peer.lanBtn) {
      return;
    }
    const ip = state.lanIps[peer.id] || "";
    peer.lanBtn.hidden = !ip;
    if (ip) {
      peer.lanBtn.textContent = "LAN " + ip;
      peer.lanBtn.title = "Скопировать " + ip;
    }
  }

  function updateLocalLanIp() {
    if (!ui.localLanIp) {
      return;
    }
    const ip = state.lanSelfIp;
    ui.localLanIp.hidden = !ip;
    if (ip) {
      ui.localLanIp.textContent = "LAN " + ip;
      ui.localLanIp.title = "Скопировать " + ip;
    }
  }

  function lanChannelLabel() {
    // Канал связи виртуальной сети (нейтрально, без брендов), локальная сеть
    // или внешний адрес, открытый через UPnP.
    const room = (state.lanInfo && state.lanInfo.room) || {};
    const endpoint = String(room.hostEndpoint || "");
    if (!endpoint) {
      return "";
    }
    const ip = endpoint.split(":")[0];
    if (
      ip.indexOf("26.") === 0 ||
      ip.indexOf("25.") === 0 ||
      ip.indexOf("10.147.") === 0 ||
      ip.indexOf("10.242.") === 0 ||
      ip.indexOf("100.64.") === 0
    ) {
      return "виртуальная сеть " + endpoint;
    }
    if (
      ip.indexOf("192.168.") === 0 ||
      ip.indexOf("172.") === 0 ||
      ip.indexOf("10.") === 0
    ) {
      return "локальная сеть " + endpoint;
    }
    return "внешний адрес " + endpoint;
  }

  function updateLanUi() {
    if (ui.lanBtn) {
      const channel = lanChannelLabel();
      // Пока WireGuard поднимает туннель, повторный клик запускает вторую
      // попытку установки службы — кнопка ждёт завершения запроса.
      ui.lanBtn.disabled = Boolean(state.lanBusy || state.lanPending);
      ui.lanBtn.classList.toggle("is-busy", Boolean(state.lanBusy || state.lanPending));
      ui.lanBtn.classList.toggle("is-smart", state.lanEnabled || state.lanPending);
      ui.lanBtn.title = state.lanEnabled
        ? "Виртуальная LAN включена" +
          (channel ? " (" + channel + ")" : "") +
          " — нажмите, чтобы выключить"
        : "Виртуальная LAN (для игр по сети)";
    }
    if (ui.lanPill) {
      const show = state.inCall && (state.lanEnabled || state.lanPending);
      ui.lanPill.hidden = !show;
      ui.lanPill.classList.toggle("is-on", state.lanEnabled);
      ui.lanPill.title = lanChannelLabel();
      if (ui.lanPillText) {
        if (state.lanEnabled) {
          ui.lanPillText.textContent = "LAN: " + (state.lanSelfIp || "вкл.");
        } else {
          // Плашка честно называет этап: туннель поднимается несколько
          // секунд, и без подписи ожидание выглядит как зависание.
          ui.lanPillText.textContent = "LAN: ожидание WireGuard…";
        }
      }
    }
    updateLocalLanIp();
  }

  function onLanIp(message) {
    const id = message && message.peerId;
    if (!id) {
      return;
    }
    const ip = String((message && message.ip) || "");
    if (ip) {
      state.lanIps[id] = ip;
    } else {
      delete state.lanIps[id];
    }
    const peer = state.peers.get(id);
    if (peer) {
      updatePeerCard(peer);
    }
  }

  function applyLanIps(map) {
    if (!map || typeof map !== "object") {
      return;
    }
    Object.keys(map).forEach((id) => {
      const ip = String(map[id] || "");
      if (ip) {
        state.lanIps[id] = ip;
      }
    });
    state.peers.forEach((peer) => updatePeerLan(peer));
  }

  function onLanState(message) {
    const lan = (message && message.lan) || {};
    mergeLanInfo({ room: lan });
    applyLanIps(message && message.ips);
    if (!state.isHost && state.lanEnabled && lan.enabled === false) {
      disableLan(true);
      showToast("Хост выключил виртуальную LAN");
      return;
    }
    updateLanUi();
  }

  function applyLanStatus(status) {
    const data = status || {};
    mergeLanInfo(data);
    state.lanEnabled = Boolean(data.enabled);
    state.lanSelfIp = String(data.virtualIp || "");
    renderLanRelay(data.relay);
    if (!state.lanEnabled) {
      state.lanPending = false;
    }
    updateLanUi();
  }

  function stopLanPoll() {
    if (state.lanPoll) {
      window.clearInterval(state.lanPoll);
      state.lanPoll = 0;
    }
  }

  function resetLanState() {
    stopLanPoll();
    state.lanEnabled = false;
    state.lanPending = false;
    state.lanSelfIp = "";
    state.lanIps = {};
    state.lanBusy = false;
    state.lanPicking = false;
    state.peers.forEach((peer) => updatePeerLan(peer));
    updateLanUi();
  }

  function startLanPoll() {
    stopLanPoll();
    state.lanPoll = window.setInterval(async () => {
      if (!state.inCall || !state.lanEnabled) {
        stopLanPoll();
        return;
      }
      try {
        const status = await lanApi("/status");
        if (!status || !status.enabled) {
          resetLanState();
          showToast("Виртуальная LAN отключена");
          return;
        }
        if (status.virtualIp && status.virtualIp !== state.lanSelfIp) {
          reportLanIp(status.virtualIp);
        }
        // Счётчики моста обновляем на каждом шаге: по ним видно, доходят ли
        // анонсы игр до участников.
        renderLanRelay(status.relay);
        updateLanUi();
      } catch (error) {
        /* сервер занят — повторим на следующем шаге */
      }
    }, 4000);
  }

  function reportLanIp(ip) {
    const value = String(ip || "");
    if (!value) {
      return;
    }
    state.lanSelfIp = value;
    updateLanUi();
    sendSignal({ type: "lan_ip", ip: value });
  }

  function afterLanEnabled(status) {
    applyLanStatus(status);
    state.lanPending = false;
    updateLanUi();
    reportLanIp(state.lanSelfIp);
    startLanPoll();
    closeLanModal();
    const channel = lanChannelLabel();
    if (!state.isHost && channel) {
      // Участнику важно знать, через какой канал он подключился к хосту.
      showToast(
        "Виртуальная LAN включена: " +
          (state.lanSelfIp || "подключено") +
          " — " +
          channel
      );
      return;
    }
    showToast(
      state.lanSelfIp
        ? "Виртуальная LAN включена: " + state.lanSelfIp
        : "Виртуальная LAN включена"
    );
  }

  async function disableLan(silent) {
    stopLanPoll();
    try {
      await lanApi("/toggle", "POST", { enabled: false });
    } catch (error) {
      /* сеть уже выключена или сервер закрыт */
    }
    if (state.lanSelfIp) {
      // Сообщаем комнате, что наш адрес больше не действует.
      sendSignal({ type: "lan_ip", ip: "" });
    }
    resetLanState();
    if (!silent) {
      showToast("Виртуальная LAN выключена");
    }
  }

  async function enableLanRequest(payload) {
    try {
      const data = await lanApi(
        "/toggle",
        "POST",
        Object.assign({ enabled: true }, payload || {})
      );
      if (data && data.ok) {
        applyLanStatus(data.status || data);
        return data;
      }
      if (data && data.needsFiles) {
        openLanModal(data);
        return data;
      }
      if (data && data.error) {
        showToast(data.error);
      }
      return data;
    } catch (error) {
      showToast(error.message || "Не удалось включить виртуальную LAN");
      return null;
    }
  }

  async function onLanToggle() {
    if (state.lanBusy) {
      return;
    }
    if (!state.inCall) {
      showToast("Виртуальная LAN включается во время звонка");
      return;
    }
    if (state.lanEnabled) {
      await disableLan(false);
      return;
    }
    state.lanBusy = true;
    try {
      const status = await lanApi("/status");
      mergeLanInfo(status || {});
      if (!status || status.available === false) {
        showToast((status && status.error) || "Виртуальная LAN недоступна");
        return;
      }
      const modules = status.modules || {};
      if (!modules.ready) {
        // Клиент WireGuard не найден — показываем модалку ручного выбора.
        openLanModal(status);
        return;
      }
      if (state.isHost) {
        showToast("Подключение виртуальной сети (ожидание WireGuard)…");
        state.lanPending = true;
        updateLanUi();
        const data = await enableLanRequest({});
        if (data && data.ok) {
          afterLanEnabled(data.status || data);
        } else {
          state.lanPending = false;
          updateLanUi();
        }
        return;
      }
      const roomLan = (state.lanInfo && state.lanInfo.room) || {};
      if (roomLan.enabled === false) {
        // Хост явно выключил сеть: просить конфиг бессмысленно.
        showToast("Сначала включите виртуальную LAN на компьютере хоста");
        return;
      }
      state.lanPending = true;
      updateLanUi();
      if (!sendSignal({ type: "lan_request" })) {
        state.lanPending = false;
        updateLanUi();
        showToast("Нет связи с комнатой — повторите позже");
      }
    } catch (error) {
      state.lanPending = false;
      updateLanUi();
      showToast(error.message || "Ошибка виртуальной LAN");
    } finally {
      state.lanBusy = false;
      // Кнопка разблокируется только после ответа сервера: иначе она
      // осталась бы disabled до следующей перерисовки статуса LAN.
      updateLanUi();
    }
  }

  async function onLanConnect(message) {
    state.lanPending = false;
    const config = String((message && message.config) || "");
    if (!config) {
      updateLanUi();
      showToast((message && message.error) || "Хост не выдал конфиг виртуальной LAN");
      return;
    }
    state.lanPending = true;
    updateLanUi();
    showToast("Подключение виртуальной сети (ожидание WireGuard)…");
    const data = await enableLanRequest({ config });
    state.lanPending = false;
    if (data && data.ok) {
      afterLanEnabled(data.status || data);
    } else {
      updateLanUi();
    }
  }

  async function pickLanExe() {
    if (state.lanPicking) {
      return;
    }
    state.lanPicking = true;
    if (ui.lanPickBtn) {
      ui.lanPickBtn.disabled = true;
    }
    hideLanError();
    try {
      const data = await lanApi("/pick-exe", "POST");
      if (!data) {
        return;
      }
      renderLanExe(data.exe);
      if (!data.ok) {
        if (!data.cancelled) {
          showLanError(LAN_HINT);
        }
        return;
      }
      closeLanModal();
      showToast("wireguard.exe выбран — включаю виртуальную LAN");
      await onLanToggle();
    } catch (error) {
      showLanError(error.message || LAN_HINT);
    } finally {
      state.lanPicking = false;
      if (ui.lanPickBtn) {
        ui.lanPickBtn.disabled = false;
      }
    }
  }

  function setupLan() {
    if (ui.lanBtn) {
      ui.lanBtn.addEventListener("click", onLanToggle);
    }
    if (ui.lanCancelBtn) {
      ui.lanCancelBtn.addEventListener("click", closeLanModal);
    }
    if (ui.lanModal) {
      ui.lanModal.addEventListener("click", (event) => {
        if (event.target === ui.lanModal) {
          closeLanModal();
        }
      });
    }
    if (ui.lanPickBtn) {
      // Диалог выбора wireguard.exe открывает бэкенд (pywebview/tkinter).
      ui.lanPickBtn.addEventListener("click", pickLanExe);
    }
    if (ui.localLanIp) {
      ui.localLanIp.addEventListener("click", (event) => {
        event.stopPropagation();
        const ip = state.lanSelfIp;
        if (!ip) {
          return;
        }
        copyText(ip)
          .then((ok) => showToast(ok ? `IP ${ip} скопирован` : "Не удалось скопировать IP"))
          .catch(() => showToast("Не удалось скопировать IP"));
      });
    }
  }





  // --------------------------- Старт и финиш звонка ------------------------- //
  function showScreen(name) {
    const callLike = name === "call" || name === "cinema";
    if (ui.home) {
      ui.home.classList.toggle("is-active", !callLike);
    }
    if (ui.call) {
      ui.call.classList.toggle("is-active", callLike);
    }
  }

  function ownTarget() {
    const port = normalizePort(
      window.location.port,
      normalizePort(config.port, DEFAULT_PORT)
    );
    // location.hostname у IPv6-ссылки приходит в скобках: [2a02::1].
    return { ip: hostFromUrl(window.location.hostname) || "127.0.0.1", port };
  }

  // Адрес гостя берётся только из кода комнаты или ссылки приглашения.
  function guestTarget() {
    const pending = state.pendingJoin;
    if (!pending || !pending.ip) {
      return null;
    }
    return { ip: pending.ip, port: normalizePort(pending.port, DEFAULT_PORT) };
  }

  function ownAddressList() {
    const network = state.network || {};
    const ips = Array.isArray(network.ips) ? network.ips : [];
    const list = ips.map((ip) => String(ip || "").trim()).filter(Boolean);
    // Свои глобальные IPv6 тоже свои: иначе гость по IPv6-коду подключится
    // к самому себе.
    const ipv6 = Array.isArray(network.ipv6Addresses) ? network.ipv6Addresses : [];
    ipv6.forEach((ip) => {
      const text = String(ip || "").trim();
      if (text) {
        list.push(text);
      }
    });
    if (network.ipv6) {
      list.push(String(network.ipv6));
    }
    return list;
  }

  function isOwnAddress(ip) {
    const text = hostFromUrl(ip).toLowerCase();
    if (!text) {
      return false;
    }
    if (["127.0.0.1", "localhost", "::1", "0.0.0.0"].indexOf(text) >= 0) {
      return true;
    }
    if (ownAddressList().some((item) => item.toLowerCase() === text)) {
      return true;
    }
    const host = hostFromUrl(window.location.hostname).toLowerCase();
    return Boolean(host) && host === text;
  }

  function setJoinHint(text, warn) {
    if (!ui.joinHint) {
      return;
    }
    ui.joinHint.textContent = text;
    ui.joinHint.classList.toggle("is-warn", Boolean(warn));
  }

  function showOwnAddressWarning() {
    setJoinHint(
      "Это адрес вашего компьютера — подключиться к самому себе нельзя. Проверьте код комнаты.",
      true
    );
    showToast("Нельзя подключиться к собственному адресу");
    if (ui.roomCodeInput) {
      ui.roomCodeInput.focus();
    }
  }

  // Пароль комнаты хранится на сервере хоста в памяти (пусто — вход свободный).
  async function applyRoomPassword(password) {
    const secret = String(password || "").trim().slice(0, MAX_ROOM_PASSWORD);
    try {
      const response = await fetch("/api/room/password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: secret }),
      });
      if (response.ok) {
        return true;
      }
      let detail = "";
      try {
        const data = await response.json();
        detail = data && data.detail ? String(data.detail) : "";
      } catch (error) {
        detail = "";
      }
      showToast(detail || `Не удалось задать пароль комнаты (HTTP ${response.status})`);
      return false;
    } catch (error) {
      showToast("Сервер комнаты недоступен: пароль не сохранён");
      return false;
    }
  }

  // ------------------------ Фон звонка: не засыпаем ------------------------- //
  // Windows гасит экран, а браузер приостанавливает звук, когда вкладка ушла в
  // фон. Пока идёт звонок держим MediaSession, Wake Lock и тихий аудиопоток,
  // чтобы собеседники оставались на связи.
  // Кинозал в системном плеере: пока идёт фильм, кнопки на наушниках и в
  // шторке телефона управляют просмотром, а не только звонком.
  function cinemaMediaSessionActive() {
    return Boolean(cinemaAvailable() && cinemaFilmOn());
  }

  // Системные «пауза/стоп» не должны обрывать звонок: возвращаем статус.
  function keepAlivePlaying() {
    const session = navigator.mediaSession;
    if (session) {
      try {
        session.playbackState = "playing";
      } catch (error) {
        /* статус недоступен */
      }
    }
    if (state.keepAliveContext && state.keepAliveContext.state !== "running") {
      state.keepAliveContext.resume().catch(() => {});
    }
    startKeepAliveAudio();
  }

  function cinemaSyncMediaState() {
    const session = navigator.mediaSession;
    if (!session) {
      return;
    }
    try {
      if (cinemaMediaSessionActive()) {
        session.playbackState =
          ui.cinemaVideo && ui.cinemaVideo.paused ? "paused" : "playing";
      }
    } catch (error) {
      /* статус недоступен */
    }
  }

  // Обработчики MediaSession зависят от режима: открытый фильм главнее
  // удержания звонка, после закрытия кинозала возвращается фон звонка.
  function syncMediaSession() {
    const session = navigator.mediaSession;
    if (!session || typeof window.MediaMetadata !== "function") {
      return;
    }
    const noop = () => {};
    const cinema = cinemaMediaSessionActive();
    const source = state.cinemaSource || {};
    const video = ui.cinemaVideo;
    const handlers = {};
    try {
      if (cinema) {
        const mediaTitle = cinemaCleanTitle(source.title);
        session.metadata = new window.MediaMetadata({
          title: String(mediaTitle || "Фильм"),
          artist: cinemaSourceTitle(source.source || source.provider) || "Кинозал",
          album: "GarnyDS",
        });
        handlers.play = () => {
          if (ui.cinemaVideo && ui.cinemaVideo.paused) {
            cinemaTogglePlay();
          }
        };
        handlers.pause = () => {
          if (ui.cinemaVideo && !ui.cinemaVideo.paused) {
            cinemaTogglePlay();
          }
        };
        handlers.stop = handlers.pause;
        handlers.seekbackward = () => cinemaNudge(-10);
        handlers.seekforward = () => cinemaNudge(10);
        handlers.previoustrack = () => cinemaNudge(-30);
        handlers.nexttrack = () => cinemaNudge(30);
        handlers.seekto = (details) => {
          const target = details && Number(details.seekTime);
          if (!Number.isFinite(target)) {
            return;
          }
          const video = ui.cinemaVideo;
          if (cinemaIsLockedViewer()) {
            flashCinema(`Перематывает ${state.cinemaLeaderName || "ведущий"}`);
            return;
          }
          seekCinemaTo(Math.max(0, target));
          cinemaSetClock(Math.max(0, target), !(video && video.paused));
        };
      } else {
        session.metadata = new window.MediaMetadata({
          title: "GarnyDS — Голосовой звонок",
          artist: "В комнате",
          album: "GarnyDS",
        });
        ["pause", "play", "stop"].forEach((action) => {
          handlers[action] = keepAlivePlaying;
        });
        ["seekbackward", "seekforward", "nexttrack", "previoustrack", "seekto"].forEach(
          (action) => {
            handlers[action] = noop;
          }
        );
      }
      session.playbackState = cinema
        ? (video && video.paused) ? "paused" : "playing"
        : "playing";
      Object.keys(handlers).forEach((action) => {
        try {
          session.setActionHandler(action, handlers[action]);
        } catch (error) {
          /* действие не поддерживается браузером */
        }
      });
    } catch (error) {
      /* метаданные недоступны */
    }
  }

  function setupMediaSession() {
    syncMediaSession();
  }

  // Тихая WAV-дорожка (1 секунда, 8 кГц, 8 бит, моно). Телефон считает вкладку
  // «играющей» и не выгружает её вместе с микрофоном, когда экран гаснет.
  function silentWavDataUri() {
    if (state.silentWav) {
      return state.silentWav;
    }
    const sampleRate = 8000;
    const dataSize = sampleRate;
    const buffer = new Uint8Array(44 + dataSize);
    const writeText = (offset, text) => {
      for (let index = 0; index < text.length; index += 1) {
        buffer[offset + index] = text.charCodeAt(index);
      }
    };
    const writeU32 = (offset, value) => {
      buffer[offset] = value & 0xff;
      buffer[offset + 1] = (value >> 8) & 0xff;
      buffer[offset + 2] = (value >> 16) & 0xff;
      buffer[offset + 3] = (value >> 24) & 0xff;
    };
    const writeU16 = (offset, value) => {
      buffer[offset] = value & 0xff;
      buffer[offset + 1] = (value >> 8) & 0xff;
    };
    writeText(0, "RIFF");
    writeU32(4, 36 + dataSize);
    writeText(8, "WAVE");
    writeText(12, "fmt ");
    writeU32(16, 16);
    writeU16(20, 1);
    writeU16(22, 1);
    writeU32(24, sampleRate);
    writeU32(28, sampleRate);
    writeU16(32, 1);
    writeU16(34, 8);
    writeText(36, "data");
    writeU32(40, dataSize);
    // В 8-битном PCM тишина — это 128, а не 0.
    buffer.fill(128, 44);
    let binary = "";
    const chunk = 0x8000;
    for (let index = 0; index < buffer.length; index += chunk) {
      binary += String.fromCharCode.apply(null, buffer.subarray(index, index + chunk));
    }
    state.silentWav = `data:audio/wav;base64,${window.btoa(binary)}`;
    return state.silentWav;
  }

  function keepAliveAudioEl() {
    if (ui.keepAliveAudio) {
      return ui.keepAliveAudio;
    }
    const el = document.createElement("audio");
    el.id = "keep-alive-audio";
    el.className = "keep-alive-audio";
    el.loop = true;
    el.setAttribute("playsinline", "");
    el.setAttribute("preload", "auto");
    el.setAttribute("aria-hidden", "true");
    document.body.appendChild(el);
    ui.keepAliveAudio = el;
    return el;
  }

  function startKeepAliveAudio() {
    const el = keepAliveAudioEl();
    if (!el) {
      return;
    }
    if (!el.getAttribute("src") || el.src.indexOf("data:audio/wav") !== 0) {
      el.src = silentWavDataUri();
    }
    el.loop = true;
    el.muted = false;
    // Громкость почти нулевая: дорожка нужна ради статуса «играет».
    el.volume = 0.0001;
    state.keepAliveAudioOn = true;
    const played = el.play();
    if (played && typeof played.catch === "function") {
      played.catch(() => {
        state.keepAliveAudioOn = false;
      });
    }
  }

  function stopKeepAliveAudio() {
    state.keepAliveAudioOn = false;
    const el = ui.keepAliveAudio;
    if (!el) {
      return;
    }
    try {
      el.pause();
    } catch (error) {
      /* уже остановлено */
    }
    el.removeAttribute("src");
    try {
      el.load();
    } catch (error) {
      /* источник уже пуст */
    }
  }


  async function requestWakeLock() {
    if (!navigator.wakeLock || state.wakeLock) {
      return;
    }
    try {
      state.wakeLock = await navigator.wakeLock.request("screen");
      state.wakeLock.addEventListener("release", () => {
        state.wakeLock = null;
      });
    } catch (error) {
      state.wakeLock = null;
    }
  }

  function releaseWakeLock() {
    const lock = state.wakeLock;
    state.wakeLock = null;
    if (lock && typeof lock.release === "function") {
      try {
        lock.release();
      } catch (error) {
        /* уже отпущен */
      }
    }
  }

  function startKeepAlive() {
    // Тихая дорожка живёт отдельно от аудиоконтекста: телефоны уважают именно
    // играющий <audio>, даже если WebAudio усыплён.
    startKeepAliveAudio();
    if (state.keepAliveContext) {
      if (state.keepAliveContext.state !== "running") {
        state.keepAliveContext.resume().catch(() => {});
      }
      return;
    }
    const Ctor = window.AudioContext || window.webkitAudioContext;
    if (!Ctor) {
      return;
    }
    try {
      const ctx = new Ctor();
      const oscillator = ctx.createOscillator();
      const gain = ctx.createGain();
      // Неслышимый тон держит аудиосессию активной, пока вкладка в фоне.
      gain.gain.value = 0.0001;
      oscillator.frequency.value = 40;
      oscillator.connect(gain);
      gain.connect(ctx.destination);
      oscillator.start();
      state.keepAliveContext = ctx;
      state.keepAliveNodes = { oscillator, gain };
    } catch (error) {
      state.keepAliveContext = null;
      state.keepAliveNodes = null;
    }
  }

  function stopKeepAlive() {
    const nodes = state.keepAliveNodes;
    const ctx = state.keepAliveContext;
    state.keepAliveContext = null;
    state.keepAliveNodes = null;
    if (nodes && nodes.oscillator) {
      try {
        nodes.oscillator.stop();
      } catch (error) {
        /* уже остановлен */
      }
    }
    if (ctx && typeof ctx.close === "function") {
      try {
        ctx.close();
      } catch (error) {
        /* уже закрыт */
      }
    }
    stopKeepAliveAudio();
    releaseWakeLock();
  }

  // Телефон в фоне иногда обрывает микрофон: трек становится ended, и голос
  // пропадает. Тогда заново берём звук и переставляем его во все соединения.
  async function checkMicAlive() {
    if (!state.inCall || state.micOn === false || !state.localStream) {
      return true;
    }
    const tracks = state.localStream.getAudioTracks();
    if (tracks.length > 0 && tracks.some((track) => track.readyState === "live")) {
      return true;
    }
    if (state.micRestoring) {
      return false;
    }
    state.micRestoring = true;
    let restored = false;
    try {
      await setNoiseMode(state.noiseMode, { silent: true });
      const fresh = state.localStream ? state.localStream.getAudioTracks() : [];
      restored = fresh.some((track) => track.readyState === "live");
    } catch (error) {
      restored = false;
    } finally {
      state.micRestoring = false;
    }
    if (restored) {
      startKeepAlive();
      showToast("Микрофон восстановлен после сворачивания");
      return true;
    }
    showToast("Микрофон отключился — включите его заново");
    return false;
  }

  function startMicWatch() {
    stopMicWatch();
    // Сторож работает и в фоне: браузер режет таймеры, но 4 секунды он держит.
    state.micWatchTimer = window.setInterval(() => {
      checkMicAlive();
    }, 4000);
  }

  function stopMicWatch() {
    if (state.micWatchTimer) {
      window.clearInterval(state.micWatchTimer);
      state.micWatchTimer = null;
    }
  }

  // Возврат из фона: возобновляем звук, проверяем микрофон и снова просим Wake Lock.
  function handleVisibilityChange() {
    if (document.visibilityState === "visible") {
      // Фильм в кинозале (в том числе автономном) должен идти дальше сам.
      cinemaResumeAfterFocus();
    }
    if (!state.inCall) {
      return;
    }
    if (state.keepAliveContext && state.keepAliveContext.state !== "running") {
      state.keepAliveContext.resume().catch(() => {});
    }
    if (state.audioContext && state.audioContext.state === "suspended") {
      state.audioContext.resume().catch(() => {});
    }
    // Дорожку перезапускаем и при уходе в фон, и при возврате.
    startKeepAliveAudio();
    const session = navigator.mediaSession;
    if (session) {
      try {
        session.playbackState = "playing";
      } catch (error) {
        /* статус недоступен */
      }
    }
    if (document.visibilityState !== "visible") {
      return;
    }
    window.setTimeout(() => {
      checkMicAlive();
    }, 600);
    requestWakeLock();
  }

  async function startCall(options) {
    if (state.inCall) {
      return;
    }
    const opts = options || {};
    const mode = opts.mode === "guest" ? "guest" : "host";
    let target = ownTarget();
    let password = "";

    if (mode === "guest") {
      // Гость может вставить код комнаты вместо адреса: разворачиваем его.
      const codeResult = await resolveJoinTarget();
      if (codeResult.handled && !codeResult.ok) {
        return;
      }
      const parsed = guestTarget();
      if (!parsed) {
        showToast("Введите код комнаты");
        setJoinHint("Введите код комнаты (15 символов) от хоста.", true);
        if (ui.roomCodeInput) {
          ui.roomCodeInput.focus();
        }
        return;
      }
      if (!state.allowSelf && isOwnAddress(parsed.ip)) {
        showOwnAddressWarning();
        return;
      }
      setJoinHint(JOIN_HINT_TEXT, false);
      target = parsed;
      password = ui.joinPasswordInput
        ? ui.joinPasswordInput.value.trim().slice(0, MAX_ROOM_PASSWORD)
        : "";
      saveConfigNow({ room_password: password });
    } else {
      password = ui.hostPasswordInput
        ? ui.hostPasswordInput.value.trim().slice(0, MAX_ROOM_PASSWORD)
        : "";
      saveConfigNow({ room_password: password });
      const applied = await applyRoomPassword(password);
      if (!applied) {
        return;
      }
    }

    state.name = readNameFromInput();
    applyOwnIdentity(state.name);
    saveConfigNow({ last_name: state.name });

    state.mode = mode;
    state.inCall = true;
    state.leaving = false;
    // Смартфон: разговорный режим звука и гарнитура вместо громкой связи;
    // по умолчанию звонок идёт в основной динамик, кнопка переключает «у уха».
    androidCallAudio(true);
    state.audioRoute = "speaker";
    state.audioRouteWanted = "speaker";
    syncAudioRouteButton("speaker");
    applyAndroidAudioRoute(true);
    scheduleAndroidAudioRoute();
    // Внутри комнаты почту не проверяем: поиск на паузе до выхода.
    emailSyncRoomState(true);
    state.isHost = mode === "host";
    // Создатель комнаты приглашает друзей, гость — нет.
    syncEmailRoomButton();
    // Звонок начался: показываем кнопку экономии и включаем слежение за играми.
    perfRender();
    if (state.perf.auto && perfCanDetect()) {
      startPerfPoll();
      perfTick().catch(() => {});
    }
    // Телефонная кнопка «Назад» должна закрывать панели комнаты, а не страницу.
    pushRoomHistoryEntry();
    // E2EE: ключ чата из пароля комнаты (пусто — только TLS-канал).
    await prepareChatCrypto(password);
    state.peerId = null;
    state.welcomed = false;
    state.pendingSignals.length = 0;
    state.roomAddress = `${target.ip}:${target.port}`;
    state.joinIp = target.ip;
    state.joinPort = target.port;
    state.joinPassword = password;
    state.reconnectAttempts = 0;

    showScreen("call");
    setStatus("Подключение к комнате…", "pending");
    if (mode === "host") {
      // «Создать комнату»: автоматический проброс портов на роутере (UPnP).
      if (!(state.upnp && state.upnp.ok)) {
        state.upnp = null;
        updateUpnpUi();
        openUpnp();
      }
    }
    updateGridCount();
    updateLocalCard();
    updateNoiseButton();
    updateScreenButton();
    // На смартфоне чат не раскрывается сам: панель закрывает весь экран звонка.
    setChatOpen(!state.mobile);
    refreshShareInfo();

    await ensureAudioContext();
    setupMediaSession();
    startKeepAlive();
    startMicWatch();
    startPingLoop();
    requestWakeLock();

    const mediaOk = await ensureMedia();
    if (mediaOk) {
      await refreshCameras();
      await refreshMicrophones();
    }

    // Адреса нужны до подключения: сервер комнаты получит их в hello и
    // сможет забрать файлы участника даже за NAT этого же роутера.
    await refreshNetwork();

    try {
      await connectSignaling(target, password);
    } catch (error) {
      const message =
        error && error.message ? error.message : "Не удалось подключиться";
      showToast(message);
      if (mode === "guest" && message.indexOf("парол") >= 0) {
        setJoinHint(
          "Неверный пароль комнаты — уточните его у хоста и попробуйте снова.",
          true
        );
        if (ui.joinPasswordInput) {
          ui.joinPasswordInput.focus();
          ui.joinPasswordInput.select();
        }
      }
      endCall({ silent: true });
      return;
    }

    if (state.inCall) {
      setStatus("Ожидание участников…", "pending");
    }
    updateGridCount();
    updateRoomStatus();
  }

  function syncLocalTracksToPeers() {
    if (!state.localStream) {
      return;
    }
    const screenVideo = state.screenStream
      ? state.screenStream.getVideoTracks()[0] || null
      : null;
    const tracks = state.localStream.getTracks().slice();
    for (const peer of peerList()) {
      let changed = false;
      for (const source of tracks) {
        const track =
          state.screenOn && source.kind === "video" && screenVideo
            ? screenVideo
            : source;
        if (track.kind === "audio") {
          // Микрофон всегда идёт через свой сендер, чтобы не перепутать его
          // с сендером системного звука демонстрации.
          let micSender = ensureMicSender(peer);
          if (!micSender) {
            try {
              peer.micSender = peer.pc.addTrack(track, state.localStream);
              micSender = peer.micSender;
              changed = true;
            } catch (error) {
              /* соединение уже закрыто */
            }
            continue;
          }
          const target = state.micOn === false ? null : track;
          if (micSender.track !== target) {
            micSender.replaceTrack(target).catch(() => {});
          }
          continue;
        }
        const sender = peer.pc
          .getSenders()
          .find((item) => item.track && item.track.kind === track.kind);
        if (!sender) {
          try {
            peer.pc.addTrack(track, state.localStream);
            changed = true;
          } catch (error) {
            /* соединение уже закрыто */
          }
          continue;
        }
        if (sender.track !== track) {
          sender.replaceTrack(track).catch(() => {});
        }
      }
      if (
        state.screenOn &&
        state.screenAudioTrack &&
        state.screenAudioTrack.readyState === "live"
      ) {
        setScreenAudioSender(peer, state.screenAudioTrack, state.screenStream);
      }
      if (changed) {
        sendOffer(peer);
      }
    }
  }

  function endCall(options) {
    const opts = options || {};
    state.leaving = true;

    if (state.ws && state.ws.readyState === WebSocket.OPEN) {
      try {
        state.ws.send(JSON.stringify({ type: "leave" }));
      } catch (error) {
        /* соединение уже закрыто */
      }
    }
    if (state.ws) {
      try {
        state.ws.close();
      } catch (error) {
        /* соединение уже закрыто */
      }
    }
    state.ws = null;
    state.welcomed = false;
    state.pendingSignals.length = 0;

    closeAllPeers();
    stopCinemaHeartbeat();
    stopScreenAudioCleaner();
    state.screenAudioTrack = null;
    state.screenAudioSendTrack = null;
    state.screenAudioLevel = null;
    state.screenAudioSilent = false;
    state.mutedPeers.clear();
    if (state.screenStream) {
      state.screenStream.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch (error) {
          /* уже остановлен */
        }
      });
    }
    state.screenStream = null;
    state.screenOn = false;
    state.cameraTrack = null;
    closeStage();
    closeCinemaPip();
    exitCinemaSolo();
    closeCinema();
    clearCinemaSource({ silent: true });
    state.cinemaPending = null;
    hideInviteModal();
    if (state.lanEnabled || state.lanPending) {
      // Клиент виртуальной сети выключается вместе со звонком (хост тоже).
      disableLan(true);
    } else {
      resetLanState();
    }
    state.chatUnread = 0;
    setChatStatus("");
    updateChatBadge();
    updateScreenButton();
    stopAnalyser("local");
    state.speakingUntil.clear();
    cinemaDuckReset();
    if (state.denoise) {
      teardownDenoise(state.denoise);
      state.denoise = null;
    }
    if (state.localStream) {
      try {
        state.localStream.getTracks().forEach((track) => track.stop());
      } catch (error) {
        /* уже остановлены */
      }
    }
    state.localStream = null;
    if (ui.localVideo) {
      ui.localVideo.srcObject = null;
      // После выхода кадр не должен оставаться в теге: следующий вход начнётся
      // с аватарки, даже если камеру ещё не включали.
      ui.localVideo.classList.add("is-video-off");
    }
    if (ui.localCard) {
      ui.localCard.classList.remove("is-speaking");
      ui.localCard.classList.remove("cam-off");
    }
    if (ui.localSpeak) {
      ui.localSpeak.classList.remove("is-on");
    }

    // Смартфон: обычный режим звука после звонка, следующий начнётся с динамика.
    cancelAndroidAudioRoute();
    androidCallAudio(false);
    state.audioRoute = "speaker";
    state.audioRouteWanted = "speaker";
    syncAudioRouteButton("speaker");
    state.inCall = false;
    // Вернулись в главное меню: продолжаем 10-минутную сессию поиска.
    emailSyncRoomState(false);
    state.peerId = null;
    state.hostId = "";
    state.bans = [];
    // Звонок закончился: слежение за играми и авто-экономия больше не нужны.
    stopPerfPoll();
    if (state.perf.active && !state.perf.manual) {
      resetPerfMode({ silent: true });
    }
    perfRender();
    closeBansModal();
    updateHostBadges();
    updateBansUi();
    // После выхода из комнаты кнопка «Друзья» возвращается только хосту.
    syncEmailRoomButton();
    state.roomAddress = "";
    if (state.isHost) {
      // Комната закрыта: встроенный STUN хоста останавливается, UDP-порт
      // освобождается (TCP-правила UPnP Python удалит при выходе).
      stopHostStun();
    }
    // Правила UPnP остаются до выхода из приложения (их удаляет Python),
    // чтобы внешний IP не пропадал из списка адресов после закрытия комнаты.
    showScreen("home");
    hideDeviceProblem();
    updateGridCount();
    updateLocalCard();
    updateLanUi();
    // Звонок закончился: окно «Доступно новое обновление» больше не мешает.
    maybeAutoShowUpdate(updateInfo());
    stopKeepAlive();
    stopMicWatch();
    stopPingLoop();
    if (!opts.silent) {
      showToast("Звонок завершён");
    }
  }
  // --------------------------- Главный экран -------------------------------- //
  function updateOwnPreview() {
    const display = cleanName(state.name);
    if (ui.localName) {
      ui.localName.textContent = display;
    }
    if (ui.localAvatar) {
      applyOwnAvatar();
    }
  }

  function setupHome() {
    if (ui.nameInput) {
      ui.nameInput.value = state.name || "";
      ui.nameInput.addEventListener("input", () => {
        const raw = ui.nameInput.value.replace(/\s+/g, " ").slice(0, MAX_NAME_LENGTH);
        state.name = raw;
        updateOwnPreview();
        saveConfig({ last_name: raw });
      });
      ui.nameInput.addEventListener("blur", () => {
        const clean = cleanName(ui.nameInput.value);
        state.name = clean;
        ui.nameInput.value = clean === DEFAULT_NAME && !ui.nameInput.value.trim() ? "" : clean;
        updateOwnPreview();
        saveConfig({ last_name: state.name });
      });
      ui.nameInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          if (ui.startHostBtn) {
            ui.startHostBtn.focus();
          }
        }
      });
    }

    if (ui.roomCodeInput) {
      ui.roomCodeInput.value = state.lastCode || "";
      ui.roomCodeInput.addEventListener("input", () => {
        const clean = ui.roomCodeInput.value
          .replace(/[^0-9A-Za-z]/g, "")
          .slice(0, ROOM_CODE_LENGTH_MAX);
        if (clean !== ui.roomCodeInput.value) {
          ui.roomCodeInput.value = clean;
        }
        state.pendingJoin = null;
        if (ui.joinHint && ui.joinHint.classList.contains("is-warn")) {
          setJoinHint(JOIN_HINT_TEXT, false);
        }
      });
      // Вставка из буфера заменяет код целиком: старый текст удалять не нужно
      // (раньше вставка дописывалась к прошлому коду и обрезалась по maxlength).
      ui.roomCodeInput.addEventListener("paste", (event) => {
        const data = event.clipboardData || window.clipboardData;
        const raw = data ? String(data.getData("text") || "") : "";
        if (!raw) {
          return;
        }
        event.preventDefault();
        ui.roomCodeInput.value = roomCodeFromText(raw);
        ui.roomCodeInput.dispatchEvent(new Event("input", { bubbles: true }));
      });
      // Фокус выделяет прежний код: ввод и вставка сразу заменяют его.
      ui.roomCodeInput.addEventListener("focus", () => {
        ui.roomCodeInput.select();
      });
      ui.roomCodeInput.addEventListener("blur", () => {
        const code = ui.roomCodeInput.value.trim();
        if (isRoomCode(code) && code !== state.lastCode) {
          state.lastCode = code;
          saveConfig({ last_code: code });
        }
      });
      ui.roomCodeInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          startCall({ mode: "guest" });
        }
      });
    }

    if (ui.hostPasswordInput) {
      ui.hostPasswordInput.value = String(config.room_password || "");
      ui.hostPasswordInput.addEventListener("input", () => {
        saveConfig({
          room_password: ui.hostPasswordInput.value.trim().slice(0, MAX_ROOM_PASSWORD),
        });
      });
      ui.hostPasswordInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          startCall({ mode: "host" });
        }
      });
    }

    if (ui.joinPasswordInput) {
      ui.joinPasswordInput.value = String(config.room_password || "");
      ui.joinPasswordInput.addEventListener("input", () => {
        saveConfig({
          room_password: ui.joinPasswordInput.value.trim().slice(0, MAX_ROOM_PASSWORD),
        });
      });
      ui.joinPasswordInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          startCall({ mode: "guest" });
        }
      });
    }

    if (ui.ipSelect) {
      ui.ipSelect.addEventListener("change", () => {
        state.addressPinned = true;
        // Выбран другой адрес — выпускаем код именно для него.
        roomCode(true).catch(() => null);
      });
    }

    if (ui.copyCodeBtn) {
      ui.copyCodeBtn.addEventListener("click", () => {
        copyRoomCode(ui.copyCodeBtn, ui.copyCodeLabel, "Скопировать код комнаты", false);
      });
    }

    if (ui.copyLinkBtn) {
      ui.copyLinkBtn.addEventListener("click", () => showBrowserWarn("primary"));
    }

    if (ui.copyLinkV6Btn) {
      ui.copyLinkV6Btn.addEventListener("click", () => showBrowserWarn("secondary"));
    }

    if (ui.inviteLinkPrimaryCopy) {
      ui.inviteLinkPrimaryCopy.addEventListener("click", () => {
        copyInviteLink(null, null, "", false, inviteLinks().primary);
      });
    }

    if (ui.inviteLinkSecondaryCopy) {
      ui.inviteLinkSecondaryCopy.addEventListener("click", () => {
        copyInviteLink(null, null, "", false, inviteLinks().secondary);
      });
    }

    if (ui.browserLinkBtn) {
      ui.browserLinkBtn.addEventListener("click", showBrowserWarn);
    }

    if (ui.browserWarnCancel) {
      ui.browserWarnCancel.addEventListener("click", hideBrowserWarn);
    }

    if (ui.browserWarnContinue) {
      ui.browserWarnContinue.addEventListener("click", confirmBrowserWarn);
    }

    if (ui.browserWarnCopy) {
      ui.browserWarnCopy.addEventListener("click", () => {
        copyBrowserLink();
      });
    }

    if (ui.browserWarnOpen) {
      ui.browserWarnOpen.addEventListener("click", openInviteInBrowser);
    }

    if (ui.browserWarnUrl) {
      ui.browserWarnUrl.addEventListener("focus", () => ui.browserWarnUrl.select());
    }

    if (ui.browserWarnModal) {
      ui.browserWarnModal.addEventListener("click", (event) => {
        if (event.target === ui.browserWarnModal) {
          hideBrowserWarn();
        }
      });
    }

    if (ui.upnpDiagnoseBtn) {
      ui.upnpDiagnoseBtn.addEventListener("click", (event) => {
        // Shift+клик — скопировать подробный отчёт в буфер обмена.
        diagnoseUpnp({ copyReport: Boolean(event && event.shiftKey) });
      });
    }

    if (ui.startHostBtn) {
      ui.startHostBtn.addEventListener("click", () => startCall({ mode: "host" }));
    }

    if (ui.joinBtn) {
      ui.joinBtn.addEventListener("click", () => startCall({ mode: "guest" }));
    }

    if (ui.homeGamesBtn) {
      // Игровой зал доступен и без комнаты: каталог и столы живут на локальном
      // сервере, свободные места занимают боты.
      ui.homeGamesBtn.addEventListener("click", () => openGames());
    }
    if (ui.homeCinemaBtn) {
      // Автономный кинозал: фильм без комнаты, на весь экран.
      ui.homeCinemaBtn.addEventListener("click", () => startCinemaSolo());
    }
  }
  // ----------------------------- Экран звонка -------------------------------- //
  function setupCall() {
    if (ui.chatSoundBtn) {
      ui.chatSoundBtn.addEventListener("click", () => {
        unlockNotifySound();
        toggleNotifySound();
      });
    }
    updateNotifySoundButton();
    if (ui.gamesSoundBtn) {
      ui.gamesSoundBtn.addEventListener("click", toggleGameSound);
    }
    updateGameSoundButton();
    if (ui.micBtn) {
      ui.micBtn.addEventListener("click", toggleMic);
    }
    // Кнопка камеры: короткий тап включает/выключает, удержание меняет камеру.
    bindCameraHold();
    if (ui.noiseBtn) {
      ui.noiseBtn.addEventListener("click", cycleNoiseMode);
    }
    if (ui.cameraSelect) {
      ui.cameraSelect.addEventListener("change", () => {
        state.cameraId = ui.cameraSelect.value;
        replaceVideoTrack();
      });
    }
    if (ui.switchCamBtn) {
      ui.switchCamBtn.addEventListener("click", switchToNextCamera);
    }
    if (ui.micSelect) {
      ui.micSelect.addEventListener("change", () => {
        applyMicDevice(ui.micSelect.value);
      });
    }
    if (ui.switchMicBtn) {
      ui.switchMicBtn.addEventListener("click", switchToNextMic);
    }
    if (ui.screenBtn) {
      ui.screenBtn.addEventListener("click", toggleScreenShare);
    }
    if (ui.chatToggleBtn) {
      ui.chatToggleBtn.addEventListener("click", toggleChatPanel);
    }
    if (ui.chatCloseBtn) {
      ui.chatCloseBtn.addEventListener("click", () => setChatOpen(false));
    }
    if (ui.chatSendBtn) {
      ui.chatSendBtn.addEventListener("click", submitChatInput);
    }
    if (ui.chatInput) {
      ui.chatInput.addEventListener("keydown", (event) => {
        if (event.key === "Enter" && !event.shiftKey) {
          event.preventDefault();
          submitChatInput();
        }
      });
      ui.chatInput.addEventListener("input", autoGrowChatInput);
    }
    if (ui.attachBtn) {
      ui.attachBtn.addEventListener("click", pickAndShareFile);
    }
    // Ctrl+V с картинкой в буфере (Win+Shift+S и «Копировать изображение»)
    // отправляет её в чат откуда угодно в окне — отдельной кнопки нет.
    document.addEventListener("paste", onChatImagePaste);
    setupImageViewer();
    if (ui.fileInput) {
      ui.fileInput.addEventListener("change", async () => {
        const file = ui.fileInput.files && ui.fileInput.files[0];
        ui.fileInput.value = "";
        if (!file) {
          return;
        }
        // Картинка из скрепки показывается превью в чате (только память).
        if (chatImageMimeOf(file.name, file.type)) {
          const sent = await sendChatImage(file);
          if (sent) {
            return;
          }
        }
        await shareBrowserFile(file);
      });
    }
    setupChatMenu();
    setupInputMenu();
    setupChatDrop();
    if (ui.stageClose) {
      ui.stageClose.addEventListener("click", closeStage);
    }
    if (ui.stageFullscreen) {
      ui.stageFullscreen.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleAppFullscreen();
      });
    }
    if (ui.stageVideo) {
      ui.stageVideo.addEventListener("dblclick", () => toggleAppFullscreen());
    }
    document.addEventListener("fullscreenchange", () => {
      if (desktopFullscreenApi()) {
        return;
      }
      state.appFullscreen = Boolean(document.fullscreenElement);
      updateFullscreenButton();
    });
    if (ui.stage) {
      ui.stage.addEventListener("click", (event) => {
        if (event.target === ui.stage) {
          closeStage();
        }
      });
    }
    if (ui.localExpandBtn) {
      ui.localExpandBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        toggleStage("local");
      });
    }
    if (ui.localVideo) {
      ui.localVideo.addEventListener("dblclick", () => toggleStage("local"));
    }
    if (ui.hangupBtn) {
      ui.hangupBtn.addEventListener("click", () => endCall());
    }
    if (ui.audioRouteBtn) {
      ui.audioRouteBtn.addEventListener("click", toggleAudioRoute);
    }
    if (ui.inviteBtn) {
      // В комнате «Пригласить» сразу копирует код: без лишнего окна.
      ui.inviteBtn.addEventListener("click", () => {
        copyRoomCode(null, null, "", false);
      });
    }
    if (ui.inviteCloseBtn) {
      ui.inviteCloseBtn.addEventListener("click", hideInviteModal);
    }
    if (ui.inviteCodeCopy) {
      ui.inviteCodeCopy.addEventListener("click", () => {
        copyRoomCode(ui.inviteCodeCopy, null, "", true);
      });
    }
    if (ui.inviteCode) {
      ui.inviteCode.addEventListener("focus", () => ui.inviteCode.select());
    }
    if (ui.inviteModal) {
      ui.inviteModal.addEventListener("click", (event) => {
        if (event.target === ui.inviteModal) {
          hideInviteModal();
        }
      });
    }
    if (ui.localName) {
      ui.localName.title = "Нажмите, чтобы изменить имя";
      ui.localName.style.cursor = "pointer";
      ui.localName.style.pointerEvents = "auto";
      ui.localName.addEventListener("click", promptRename);
    }
    if (ui.overlayRetry) {
      ui.overlayRetry.addEventListener("click", async () => {
        hideDeviceProblem();
        const ok = await ensureMedia();
        if (ok) {
          await refreshCameras();
          await refreshMicrophones();
          syncLocalTracksToPeers();
        }
      });
    }
    if (ui.overlayClose) {
      ui.overlayClose.addEventListener("click", hideDeviceProblem);
    }
    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) {
      navigator.mediaDevices.addEventListener("devicechange", () => {
        refreshMicrophones();
        if (state.inCall) {
          refreshCameras();
        }
      });
    }
    document.addEventListener("click", resumeBlockedAudio, true);
    document.addEventListener("keydown", onGlobalKey);
    // Кинозал слушает клавиши первым, в фазе захвата: нативные кнопки <video>
    // и ползунки перемотки/громкости иначе забирают пробел и стрелки себе.
    document.addEventListener("keydown", onCinemaKeyCapture, true);
    window.addEventListener("beforeunload", () => {
      // Перекодировщик фильма живёт на сервере комнаты: без этого запроса
      // ffmpeg продолжал бы читать файл после закрытия окна зрителя.
      if (cinemaTranscodeActive()) {
        stopCinemaTranscode(true);
      }
      if (state.inCall) {
        endCall({ silent: true });
      }
    });
  }

  // Поля, где пробел и стрелки печатают текст или двигают значение, забирают
  // клавиши себе. Ползунки громкости и перемотки кинозала сюда не входят:
  // при фокусе на них пробел остаётся паузой фильма.
  function isTypingTarget(target) {
    if (!target || !target.tagName) {
      return false;
    }
    const tag = target.tagName.toLowerCase();
    if (tag === "textarea" || tag === "select" || target.isContentEditable) {
      return true;
    }
    if (tag !== "input") {
      return false;
    }
    const type = String(target.type || "text").toLowerCase();
    const soft = [
      "range",
      "checkbox",
      "radio",
      "file",
      "button",
      "submit",
      "reset",
      "color",
      "image",
    ];
    return soft.indexOf(type) === -1;
  }

  function onGlobalKey(event) {
    if (event.defaultPrevented || isTypingTarget(event.target)) {
      return;
    }
    if (event.ctrlKey || event.altKey || event.metaKey) {
      return;
    }
    const key = event.key.toLowerCase();
    // Раскладка может быть русской: буквенные горячие клавиши ловим и по коду.
    const code = String(event.code || "");
    const letter = (name) => code === `Key${name.toUpperCase()}` || key === name;
    if (key === "escape" && ui.browserWarnModal && !ui.browserWarnModal.hidden) {
      event.preventDefault();
      hideBrowserWarn();
      return;
    }
    if (key === "escape" && state.rulesOpen) {
      event.preventDefault();
      hideGameRules();
      return;
    }
    if (letter("k")) {
      event.preventDefault();
      toggleCinema();
      return;
    }
    if (key === "escape" && state.cinemaCatalogOpen) {
      event.preventDefault();
      // Esc сначала закрывает панель истории, затем возвращает к выдаче,
      // если открыта панель деталей, и только потом закрывает окно каталога.
      if (state.cinemaHistoryOpen) {
        cinemaHistoryShow(false);
        return;
      }
      if (state.cinemaCatalogPick) {
        cinemaDetailsHide();
        return;
      }
      // Вкладка «Избранное» закрывается раньше окна каталога: сначала
      // возвращаемся к поиску и витрине.
      if (state.cinemaFavoritesOpen) {
        cinemaFavoritesShow(false);
        return;
      }
      cinemaCatalogClose();
      return;
    }
    if (key === "escape" && state.cinemaFullscreen) {
      event.preventDefault();
      exitCinemaFullscreen();
      return;
    }
    if (key === "escape" && state.gamesOpen && !state.gamesMinimized) {
      event.preventDefault();
      closeGames();
      return;
    }
    if (key === "escape" && state.cinemaOpen) {
      event.preventDefault();
      closeCinema();
      return;
    }
    if (letter("f") && state.cinemaOpen) {
      event.preventDefault();
      toggleCinemaFullscreen();
      return;
    }
    if (letter("p") && state.cinemaOpen) {
      event.preventDefault();
      toggleCinemaPip();
      return;
    }
    // Пробел, стрелки, M и медиа-клавиши кинозала обрабатываются раньше, в
    // onCinemaKeyCapture: нативный плеер и ползунки не должны их забирать.
    if (key === "escape" && state.bansOpen) {
      event.preventDefault();
      closeBansModal();
      return;
    }
    if (key === "g") {
      event.preventDefault();
      toggleGames();
      return;
    }
    if (key === "escape" && state.gamesOpen) {
      event.preventDefault();
      closeGames();
      return;
    }
    if (key === "escape" && state.stageId) {
      event.preventDefault();
      closeStage();
      return;
    }
    if (key === "f" && state.stageId) {
      event.preventDefault();
      toggleAppFullscreen();
      return;
    }
    if (!state.inCall) {
      return;
    }
    if (letter("m")) {
      // Пока в кинозале идёт фильм, M глушит его (см. onCinemaKeyCapture), а не
      // микрофон: иначе клавиша выключала бы голос вместо звука фильма.
      if (state.cinemaOpen && cinemaControlReady()) {
        return;
      }
      event.preventDefault();
      toggleMic();
    } else if (letter("v")) {
      event.preventDefault();
      toggleCam();
    } else if (key === "n") {
      event.preventDefault();
      cycleNoiseMode();
    } else if (key === "s") {
      event.preventDefault();
      toggleScreenShare();
    } else if (key === "c") {
      event.preventDefault();
      toggleChatPanel();
    } else if (key === "escape") {
      if (guideVisible()) {
        hideGuide();
      } else if (ui.inviteModal && !ui.inviteModal.hidden) {
        hideInviteModal();
      } else if (ui.overlay && ui.overlay.classList.contains("is-visible")) {
        hideDeviceProblem();
      }
    }
  }
  // Окна поверх кинозала: пока они открыты, пробел и стрелки принадлежат им.
  function cinemaKeysBlocked() {
    return Boolean(
      state.cinemaCatalogOpen ||
        state.rulesOpen ||
        state.bansOpen ||
        state.gamesOpen ||
        state.stageId ||
        (ui.browserWarnModal && !ui.browserWarnModal.hidden) ||
        (ui.inviteModal && !ui.inviteModal.hidden) ||
        (ui.overlay && ui.overlay.classList.contains("is-visible")) ||
        guideVisible()
    );
  }

  // Медиа-клавиши клавиатуры и гарнитуры: ⏯, ⏹, ⏭, ⏮, ⏪, ⏩. Работают при
  // любом фокусе — даже когда курсор стоит в поле ввода ссылки.
  function cinemaMediaKey(event, code) {
    if (!cinemaControlReady()) {
      return false;
    }
    const video = ui.cinemaVideo;
    const paused = !video || video.paused;
    const handled = (run) => {
      event.preventDefault();
      event.stopPropagation();
      // Удержание клавиши не должно дёргать паузу туда-сюда.
      if (!event.repeat) {
        run();
      }
      return true;
    };
    if (code === "MediaPlayPause") {
      return handled(() => cinemaTogglePlay());
    }
    if (code === "MediaPlay") {
      return handled(() => {
        if (paused) {
          cinemaTogglePlay();
        }
      });
    }
    if (code === "MediaPause" || code === "MediaStop") {
      return handled(() => {
        if (!paused) {
          cinemaTogglePlay();
        }
      });
    }
    if (code === "MediaTrackNext" || code === "MediaFastForward") {
      return handled(() => cinemaNudge(30));
    }
    if (code === "MediaTrackPrevious" || code === "MediaRewind") {
      return handled(() => cinemaNudge(-30));
    }
    return false;
  }

  // Кинозал забирает клавиши первым: иначе нативные кнопки <video controls>
  // (фокус после клика по плееру, полный экран) и ползунки перемотки/громкости
  // «съедают» пробел и стрелки, и пауза с клавиатуры не срабатывает.
  function onCinemaKeyCapture(event) {
    if (event.defaultPrevented) {
      return;
    }
    const code = String(event.code || "");
    const key = String(event.key || "").toLowerCase();
    if (cinemaMediaKey(event, code)) {
      return;
    }
    if (event.ctrlKey || event.altKey || event.metaKey) {
      return;
    }
    if (!cinemaControlReady() || cinemaKeysBlocked()) {
      return;
    }
    // В поле ввода пробел печатает пробел, а стрелки двигают курсор.
    if (isTypingTarget(event.target) || isTypingTarget(document.activeElement)) {
      return;
    }
    if (code === "Space" || key === " " || key === "spacebar") {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) {
        cinemaTogglePlay();
      }
      return;
    }
    if (key === "arrowleft" || key === "arrowright") {
      event.preventDefault();
      event.stopPropagation();
      const step = event.shiftKey ? 30 : 10;
      cinemaNudge(key === "arrowright" ? step : -step);
      return;
    }
    if (key === "arrowup" || key === "arrowdown") {
      event.preventDefault();
      event.stopPropagation();
      cinemaVolumeNudge(key === "arrowup" ? 0.05 : -0.05);
      return;
    }
    if (key === "m" || code === "KeyM") {
      event.preventDefault();
      event.stopPropagation();
      if (!event.repeat) {
        cinemaToggleMute();
      }
      return;
    }
  }

  // ------------------- Кнопка «Назад» на телефоне --------------------------- //
  // В комнате системная кнопка «Назад» сначала закрывает открытые панели
  // (игры, кинозал, развёрнутый участник, чат), и только следующим нажатием
  // спрашивает про выход из комнаты.
  function pushRoomHistoryEntry() {
    if (!state.mobile) {
      return;
    }
    try {
      history.pushState({ garnyRoom: true }, "");
    } catch (err) {
      // Во встроенном webview истории может не быть — панели закрываются и так.
    }
  }

  function setupMobileBackGuard() {
    window.addEventListener("popstate", () => {
      if (!state.mobile || !state.inCall) {
        return;
      }
      // Сразу возвращаем запись в историю: следующее «Назад» тоже перехватим.
      pushRoomHistoryEntry();
      if (state.gamesOpen) {
        closeGames();
        return;
      }
      if (state.cinemaOpen) {
        if (state.cinemaFullscreen) {
          Promise.resolve(exitCinemaFullscreen()).catch(() => {});
          return;
        }
        closeCinema();
        return;
      }
      if (state.stageId) {
        closeStage();
        return;
      }
      if (state.chatOpen) {
        setChatOpen(false);
        return;
      }
      if (window.confirm("Выйти из комнаты?")) {
        endCall();
      }
    });
  }
  // ------------------------ Окно партии (?mini=1) --------------------------- //
  // Окно партии — тот же интерфейс, открытый с флагами ?mini=1&table=…&peer=…
  // Комнату, звонок и остальные экраны оно не поднимает: сразу открывает стол
  // и опрашивает его, а всё лишнее скрыто стилями (body.is-game-mini).
  function gameMiniParams() {
    let search = "";
    try {
      search = String(window.location.search || "");
    } catch (err) {
      search = "";
    }
    if (!search) {
      return null;
    }
    let params = null;
    try {
      params = new URLSearchParams(search);
    } catch (err) {
      return null;
    }
    if (!params || params.get("mini") !== "1") {
      return null;
    }
    return {
      table: String(params.get("table") || "").trim(),
      lobby: params.get("lobby") === "1",
      peer: String(params.get("peer") || "").trim(),
      name: String(params.get("name") || "").trim(),
      room: String(params.get("room") || "").trim(),
    };
  }

  function gameMiniPollStop() {
    if (state.gamesMiniPoll.timer) {
      clearTimeout(state.gamesMiniPoll.timer);
    }
    state.gamesMiniPoll.timer = 0;
    state.gamesMiniPoll.errors = 0;
  }

  function gameMiniPollStart() {
    gameMiniPollStop();
    if (!state.gameMiniTable) {
      return;
    }
    state.gamesMiniPoll.timer = setTimeout(gameMiniPollTick, GAME_POLL_MS);
  }

  async function gameMiniPollTick() {
    const id = state.gameMiniTable;
    state.gamesMiniPoll.timer = 0;
    if (!id) {
      return;
    }
    let fresh = null;
    try {
      fresh = await gamesApi(
        "/tables/" + encodeURIComponent(id) + "?peer=" + encodeURIComponent(gamesPeerId())
      );
    } catch (err) {
      fresh = null;
    }
    if (state.gameMiniTable !== id) {
      return;
    }
    if (fresh && fresh.id) {
      state.gamesMiniPoll.errors = 0;
      const sig = JSON.stringify(fresh);
      if (sig !== state.gameMiniSig) {
        state.gameMiniSig = sig;
        state.gameTable = fresh;
        renderGameTable();
      }
    } else {
      state.gamesMiniPoll.errors += 1;
      if (state.gamesMiniPoll.errors >= GAME_POLL_ERRORS) {
        // Стол закрыли или игрока убрали из-за стола: снимок и номер стола
        // сбрасываем — окно вернётся в игровой зал (renderGameTable).
        state.gameMiniSig = "";
        state.gameTable = null;
        state.gameMiniTable = "";
        renderGameTable();
      }
    }
    if (state.gameMiniTable === id) {
      state.gamesMiniPoll.timer = setTimeout(gameMiniPollTick, GAME_POLL_MS);
    }
  }

  // Запуск страницы в окне партии: только стол и его опрос, без комнаты.
  async function initGameMiniWindow(params) {
    state.gameMiniWindow = true;
    state.gameMiniTable = params.table;
    state.gameMiniKey = params.table || "lobby";
    state.shell = true;
    state.guestView = false;
    if (document.body) {
      document.body.classList.add("is-game-mini", "is-native-shell");
    }
    if (ui.gamesScreen) {
      ui.gamesScreen.classList.remove("is-minimized");
      ui.gamesScreen.classList.add("is-open");
      ui.gamesScreen.setAttribute("aria-hidden", "false");
    }
    if (params.peer) {
      // Идентификатор игрока тот же, что в главном окне: стол узнаёт своего.
      state.peerId = params.peer;
    }
    if (params.name) {
      state.name = params.name;
    }
    if (params.room && /^https?:\/\//i.test(params.room)) {
      // Сервер комнаты: столы комнаты живут на нём, а окно открыто с локального
      // сервера приложения. Без этого гость видел в окне зала пустой список.
      state.roomBase = params.room;
    }
    try {
      applyLang(readLangChoice(), { silent: true });
    } catch (err) {
      /* словарь недоступен — интерфейс останется на русском */
    }
    setupGames();
    setupGameMiniBar();
    // Каталог игр нужен для названий («Дурак», «Шахматы»), а сам стол берём
    // отдельным запросом: openGameTable() поднял бы второй опрос.
    try {
      await refreshGames();
    } catch (err) {
      /* каталог недоступен — стол всё равно попробуем открыть */
    }
    if (!state.gameMiniTable) {
      // Окно без стола — это окно игрового зала: выбираем игру, создаём стол и
      // смотрим список столов прямо в нём, не открывая главное окно.
      state.gameTable = null;
      renderGamesLobby();
      renderGameTable();
      return;
    }
    try {
      const table = await gamesApi(
        "/tables/" + encodeURIComponent(state.gameMiniTable) + "?peer=" + encodeURIComponent(gamesPeerId())
      );
      if (table && table.id) {
        state.gameTable = table;
        state.gameMiniSig = JSON.stringify(table);
      }
    } catch (err) {
      state.gameTable = null;
      state.gameMiniSig = "";
      // Стол недоступен (закрыт, пока окно открывалось): окно становится
      // окном игрового зала.
      state.gameMiniTable = "";
    }
    renderGameTable();
    gameMiniPollStart();
  }

  // Окно игрового зала без стола: список столов обновляется сам, чтобы чужой
  // стол появился в окне без нажатия «Обновить».
  const GAME_MINI_LOBBY_MS = 4000;

  function gameMiniLobbyPollStop() {
    if (state.gamesMiniPoll.lobbyTimer) {
      clearTimeout(state.gamesMiniPoll.lobbyTimer);
    }
    state.gamesMiniPoll.lobbyTimer = 0;
  }

  function gameMiniLobbyPollStart() {
    gameMiniLobbyPollStop();
    if (!state.gameMiniWindow || state.gameMiniTable) {
      return;
    }
    state.gamesMiniPoll.lobbyTimer = setTimeout(gameMiniLobbyPollTick, GAME_MINI_LOBBY_MS);
  }

  async function gameMiniLobbyPollTick() {
    state.gamesMiniPoll.lobbyTimer = 0;
    if (!state.gameMiniWindow || state.gameMiniTable) {
      return;
    }
    try {
      await refreshGames();
    } catch (err) {
      /* сервер недоступен — попробуем на следующем шаге */
    }
    if (!state.gameMiniTable) {
      gameMiniLobbyPollStart();
    }
  }

  // ------------------- Своя шапка безрамочного окна партии ------------------ //
  // Системной рамки и заголовка Windows у окна партии нет, поэтому перетаскивание,
  // сворачивание, закрытие и изменение размера делает своя шапка внутри страницы.
  // Перетаскивание берёт на себя pywebview: он сам тащит окно за элемент с
  // классом .pywebview-drag-region (#game-mini-drag).
  function gameMiniApiCall(name, ...args) {
    const api = gamesMiniApi();
    if (!api || typeof api[name] !== "function") {
      return null;
    }
    try {
      return Promise.resolve(api[name](...args)).catch(() => null);
    } catch (err) {
      return null;
    }
  }

  // Ключ окна в главном окне: номер стола или "lobby" (окно игрового зала).
  function gameMiniKey() {
    return (
      state.gameMiniKey ||
      state.gameMiniTable ||
      (state.gameTable && state.gameTable.id) ||
      "lobby"
    );
  }

  function gameMiniCloseWindow() {
    if (gameMiniApiCall("close_game_mini", gameMiniKey())) {
      return;
    }
    if (state.gameMiniWindow) {
      window.close();
    }
  }

  // Заголовок окна: название игры и стола, пока стол открыт, иначе — «Окно партии».
  function gameMiniBarRender() {
    if (!state.gameMiniWindow || !ui.gameMiniBarTitle) {
      return;
    }
    const table = state.gameTable;
    if (table && table.id) {
      const title = String(table.title || table.id || "");
      const game = gameTitle(table.gameId);
      // Название стола часто совпадает с названием игры — не повторяем его.
      setText(ui.gameMiniBarTitle, title && title !== game ? game + " · " + title : title || game);
    } else {
      setText(ui.gameMiniBarTitle, "Окно партии");
    }
  }

  // Ручка размера: тянем — окно меняет размер через мост pywebview.
  function gameMiniResizeStart(event) {
    if (event.button !== 0 || !gamesMiniApi()) {
      return;
    }
    event.preventDefault();
    const startX = event.clientX;
    const startY = event.clientY;
    const startW = window.innerWidth;
    const startH = window.innerHeight;
    const key = gameMiniKey();
    const onMove = (ev) => {
      const width = Math.round(startW + (ev.clientX - startX));
      const height = Math.round(startH + (ev.clientY - startY));
      gameMiniApiCall("mini_resize", key, width, height);
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }

  function setupGameMiniBar() {
    if (!state.gameMiniWindow) {
      return;
    }
    if (ui.gameMiniBar) {
      ui.gameMiniBar.hidden = false;
    }
    if (ui.miniWinResize) {
      ui.miniWinResize.hidden = false;
    }
    if (ui.miniWinMin) {
      ui.miniWinMin.addEventListener("click", () => {
        gameMiniApiCall("mini_minimize", gameMiniKey());
      });
    }
    if (ui.miniWinClose) {
      ui.miniWinClose.addEventListener("click", gameMiniCloseWindow);
    }
    if (ui.miniWinResize) {
      ui.miniWinResize.addEventListener("mousedown", gameMiniResizeStart);
    }
    window.addEventListener("resize", () => {
      gameMiniFitTable();
    });
    // Esc в окне партии: сначала закрывает правила игры, затем само окно.
    // Поле ставки покера обрабатывает Esc само (сбрасывает ставку).
    document.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || event.defaultPrevented) {
        return;
      }
      if (state.gameRaiseFocus) {
        return;
      }
      const target = event.target;
      if (target && target.closest && target.closest("[data-gpraise-input]")) {
        return;
      }
      event.preventDefault();
      if (state.rulesOpen) {
        hideGameRules();
        return;
      }
      gameMiniCloseWindow();
    });
  }

  // Подгонка стола под окно: доски в окне партии занимают всю ширину, поэтому
  // по высоте стол может не поместиться. Масштаб (zoom) подбирается так, чтобы
  // стол целиком влезал в окно без прокрутки; окно растянули — стол крупнее.
  const GAME_MINI_FIT_MIN = 0.8;

  function gameMiniFitTable() {
    const view = ui.gamesTableView;
    const area = ui.gamesBoardArea;
    if (!view || !area) {
      return;
    }
    if (!state.gameMiniWindow || view.hidden || !state.gameTable) {
      view.style.zoom = "";
      return;
    }
    const style = window.getComputedStyle ? getComputedStyle(area) : null;
    const padX = style ? (parseFloat(style.paddingLeft) || 0) + (parseFloat(style.paddingRight) || 0) : 0;
    const padY = style ? (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0) : 0;
    const availW = area.clientWidth - padX;
    const availH = area.clientHeight - padY;
    view.style.zoom = "";
    const needW = view.scrollWidth;
    const needH = view.scrollHeight;
    if (availW <= 0 || availH <= 0 || needW <= 0 || needH <= 0) {
      return;
    }
    let scale = Math.min(availW / needW, availH / needH);
    scale = Math.max(GAME_MINI_FIT_MIN, Math.min(1, scale));
    view.style.zoom = String(Math.round(scale * 1000) / 1000);
    // Доводка: zoom пересчитывает раскладку, поэтому проверяем по факту —
    // осталась ли у области стола прокрутка.
    for (let step = 0; step < 8 && scale > GAME_MINI_FIT_MIN + 0.001; step += 1) {
      const fit =
        area.scrollHeight <= area.clientHeight + 2 && area.scrollWidth <= area.clientWidth + 2;
      if (fit) {
        break;
      }
      scale = Math.max(GAME_MINI_FIT_MIN, scale - 0.03);
      view.style.zoom = String(Math.round(scale * 1000) / 1000);
    }
  }

  // -------------------------------- Старт ----------------------------------- //
  async function init() {
    // Окно партии (?mini=1): только игровой стол, без комнаты и звонка.
    const miniParams = gameMiniParams();
    if (miniParams) {
      await initGameMiniWindow(miniParams);
      return;
    }
    // Окружение определяем до чтения настроек: гость в браузере берёт только свои.
    const guest = applyEnvironment();
    if (guest) {
      setupGuestView();
    }
    applyHostRestrictions();
    document.addEventListener("visibilitychange", handleVisibilityChange);
    restoreNoiseMode();
    const loaded = await loadConfig();
    const savedName = String(loaded.last_name || "").trim();
    state.name = savedName;
    const savedCode = String(loaded.last_code || "").trim();
    state.lastCode = isRoomCode(savedCode) ? savedCode : "";
    state.joinIp = "";
    state.joinPort = DEFAULT_PORT;
    state.cameraId = "";
    state.maxPeers = MAX_PEERS;

    updateOwnPreview();
    setupHome();
    setupGuide();
    setupUpdate();
    setupTheme();
    setupAvatarPicker();
    setupLang();
    setupPerf();
    setupEmail();
    applyInviteLink();
    setupCall();
    setupMobileBackGuard();
    setupGames();
    setupCinema();
    // Роль в кинозале известна сразу: гостю из браузера управление не нужно.
    updateCinemaRoleUi();
    setupLan();
    setupBans();
    setupStun();
    setupUpnpRetry();
    updateGridCount();
    updateNoiseButton();
    updateScreenButton();
    updateChatBadge();
    updateLanUi();
    setChatOpen(!state.mobile);
    refreshMicrophones();
    refreshShareInfo();
    updateResponsiveChrome();
    window.addEventListener("resize", updateResponsiveChrome);
    // Браузер разрешает звук только после действия пользователя: первый клик
    // готовит контекст уведомлений, дальше сигнал срабатывает сразу.
    document.addEventListener("pointerdown", unlockNotifySound, {
      once: true,
      passive: true,
    });

    if (guest) {
      // Хост остаётся при своих настройках: адрес, UPnP и локальную сеть не трогаем.
      return;
    }

    await refreshNetwork();
    startVersionRefresh();
    // Сохранённый список STUN + каскадная проверка «белый/серый IP».
    await loadStunServers();
    // Автопроброс при запуске: внешний IP сразу появляется в списке адресов.
    // Он же возвращает свежий статус IP, поэтому отдельная проверка запускается
    // только как резерв — иначе первый старт показывал «порт не открыт».
    openUpnp(true).then(() => {
      if (!state.ipStatus || !state.ipStatus.ok) {
        checkIpStatus();
      }
    });
    if (ui.nameHint) {
      ui.nameHint.textContent = "Имя видят остальные участники комнаты.";
    }
    if (ui.memoHint) {
      ui.memoHint.textContent = MEMO_HINT_TEXT;
    }
    if (ui.joinHint && !state.inviteHandled) {
      ui.joinHint.textContent = JOIN_HINT_TEXT;
    }
    updateUpnpUi();
  }

  // ------------------------------ Игровой зал ------------------------------- //
  const GAME_SUITS = { H: "♥", D: "♦", C: "♣", S: "♠" };
  const GAME_BOT_LEVELS = ["easy", "medium", "hard"];
  const GAME_BOT_LEVEL_LABELS = { easy: "Лёгкий", medium: "Средний", hard: "Сложный" };
  const GAME_CVET_COLORS = { R: "красный", Y: "жёлтый", G: "зелёный", B: "синий" };
  const GAME_CVET_VALUES = {
    skip: "пропуск",
    rev: "заворот",
    "+2": "+2",
    wild: "заказ цвета",
    wild4: "+4",
  };
  const GAME_CVET_SYMBOLS = { skip: "⊘", rev: "⇄", "+2": "+2", wild: "★", wild4: "+4" };
  const CHESS_PIECES = {
    k: "♚",
    q: "♛",
    r: "♜",
    b: "♝",
    n: "♞",
    p: "♟",
    K: "♔",
    Q: "♕",
    R: "♖",
    B: "♗",
    N: "♘",
    P: "♙",
  };
  const CHESS_FILES = "abcdefgh";
  const GAME_PEER_KEY = "garnyds.gamePeer";

  function gamesEsc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // Перерисовка только при изменении содержимого.
  //
  // Сервер рассылает состояние стола после каждого хода ботов (раз в 1–3 с), и
  // если в ответ на это безусловно переписывать innerHTML, браузер теряет
  // клик (mousedown остаётся на старом узле, mouseup приходит на новом — и
  // событие click до кнопки не доходит), а открытый <select> в форме создания
  // стола закрывается сам собой. Поэтому пишем в DOM только когда HTML реально
  // изменился.
  function setHtml(el, html) {
    if (!el) {
      return;
    }
    const next = html == null ? "" : String(html);
    if (el.__garnyHtml === next) {
      return;
    }
    const active = document.activeElement;
    let keepFocus = "";
    if (active && active !== el && el.contains(active)) {
      keepFocus = active.id || "";
    }
    el.__garnyHtml = next;
    el.innerHTML = next;
    if (keepFocus) {
      const again = el.querySelector("#" + keepFocus);
      if (again && typeof again.focus === "function") {
        again.focus({ preventScroll: true });
      }
    }
  }

  function setText(el, text) {
    if (!el) {
      return;
    }
    const next = text == null ? "" : String(text);
    if (el.__garnyText === next) {
      return;
    }
    el.__garnyText = next;
    el.textContent = next;
  }

  function gamesPeerId() {
    if (state.peerId) {
      return state.peerId;
    }
    if (!state.gamePeer) {
      let saved = "";
      try {
        saved = localStorage.getItem(GAME_PEER_KEY) || "";
      } catch (err) {
        saved = "";
      }
      if (!saved) {
        saved = "solo-" + Math.random().toString(36).slice(2, 10);
        try {
          localStorage.setItem(GAME_PEER_KEY, saved);
        } catch (err) {
          saved = "solo-local";
        }
      }
      state.gamePeer = saved;
    }
    return state.gamePeer;
  }

  function gamesPlayerName() {
    return String(state.name || "").trim() || DEFAULT_NAME;
  }

  const GAMES_REQUEST_TIMEOUT_MS = 12000;

  async function gamesApi(path, method, body) {
    const options = { method: method || "GET", cache: "no-store" };
    if (body !== undefined && body !== null) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    // Без таймаута зависший запрос навсегда оставлял state.gameBusy = true, и
    // все игровые кнопки молча переставали реагировать до перезагрузки.
    let timer = null;
    if (typeof AbortController === "function") {
      const controller = new AbortController();
      options.signal = controller.signal;
      timer = window.setTimeout(() => controller.abort(), GAMES_REQUEST_TIMEOUT_MS);
    }
    let response = null;
    try {
      response = await fetch(roomUrl("/api/games" + path), options);
    } catch (err) {
      if (err && err.name === "AbortError") {
        throw new Error("Сервер не отвечает (" + Math.round(GAMES_REQUEST_TIMEOUT_MS / 1000) + " с)");
      }
      throw err;
    } finally {
      if (timer !== null) {
        window.clearTimeout(timer);
      }
    }
    let data = null;
    try {
      data = await response.json();
    } catch (err) {
      data = null;
    }
    if (!response.ok) {
      let detail = "HTTP " + response.status;
      if (data && typeof data.detail === "string") {
        detail = data.detail;
      } else if (data && Array.isArray(data.detail) && data.detail.length) {
        detail = String(data.detail[0].msg || "Неверные данные");
      }
      throw new Error(detail);
    }
    return data;
  }

  async function gameRequest(path, method, body) {
    if (state.gameBusy) {
      showToast("Дождитесь ответа на предыдущее действие");
      return null;
    }
    state.gameBusy = true;
    try {
      return await gamesApi(path, method || "GET", body);
    } catch (err) {
      showToast(err.message || "Ошибка игрового запроса");
      return null;
    } finally {
      state.gameBusy = false;
    }
  }

  // ----------------------------- Правила игр -------------------------------- //
  // Краткие правила для модалки «? Правила»: только по текущей игре.
  const GAME_RULES = {
    tictactoe: {
      title: "Крестики-нолики",
      sub: "3×3 · соберите три своих знака в ряд",
      html:
        "<h4>Цель</h4><p>Соберите <strong>три своих знака</strong> подряд по горизонтали, вертикали или диагонали раньше соперника.</p>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Игрок «X» ходит первым, затем ходы чередуются.</li>" +
        "<li>Нажмите на свободную клетку — в неё поставится ваш знак.</li>" +
        "<li>Клетки, занятые знаком, выбрать нельзя.</li>" +
        "<li>Если все девять клеток заняты, а ряда нет — ничья.</li></ul>" +
        "<h4>Управление</h4><p>Клик по клетке поля. В партии с ботом бот отвечает автоматически.</p>",
    },
    chess: {
      title: "Шахматы",
      sub: "классические правила · мат и пат",
      html:
        "<h4>Цель</h4><p>Поставить мат королю соперника: шах, от которого нет защиты и ходов.</p>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Нажмите на свою фигуру — подсветятся допустимые поля.</li>" +
        "<li>Нажмите на подсвеченное поле, чтобы сделать ход.</li>" +
        "<li>Пешка, дошедшая до последней горизонтали, превращается в <strong>ферзя</strong>.</li>" +
        "<li>Доступны рокировка и взятие на проходе, если они разрешены правилами.</li>" +
        "<li>Если ходов нет, а шаха нет — пат (ничья).</li></ul>" +
        "<h4>Управление</h4><p>Два клика: фигура → поле. Выбранная фигура выделяется рамкой.</p>",
    },
    checkers: {
      title: "Шашки",
      sub: "взятие обязательно · дамки бьют в любую сторону",
      html:
        "<h4>Цель</h4><p>Съешьте все шашки соперника или лишите его возможности ходить.</p>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Шашки ходят по диагонали на одну клетку вперёд, бьют через шашку соперника.</li>" +
        "<li><strong>Бить обязательно</strong>: если есть взятие, обычный ход недоступен.</li>" +
        "<li>Можно бить серией — несколько взятий подряд одним ходом.</li>" +
        "<li>Шашка, дошедшая до последней линии, становится дамкой и ходит по диагонали в любую сторону.</li></ul>" +
        "<h4>Управление</h4><p>Клик по шашке → подсвеченное поле. Для серии взятий выбирайте следующее поле.</p>",
    },
    backgammon: {
      title: "Нарды",
      sub: "длинные и короткие · два кубика · сброс в дом",
      html:
        "<h4>Цель</h4><p>Первым вывести все 15 шашек в свой дом и снять их с доски.</p>" +
        "<h4>Варианты</h4><ul>" +
        "<li><strong>Длинные нарды:</strong> 15 шашек на голове, все идут в одну сторону, выбивания нет, бар не используется. В поле <em>вариант</em> выберите <code>long</code>.</li>" +
        "<li><strong>Короткие нарды:</strong> классическая расстановка 2-5-3-5, разрешено выбивание и бар (<code>short</code>).</li></ul>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Ход — <strong>два кубика</strong>; дубль даёт четыре хода.</li>" +
        "<li>Свои шашки на пункте не мешают: ставить на них можно, счётчик растёт.</li>" +
        "<li>Короткие нарды: одиночная шашка соперника <strong>выбивается</strong> и уходит на бар; пока шашка на баре, ход единственный — ввод в дом соперника.</li>" +
        "<li>Длинные нарды: за один ход с головы снимается <strong>одна</strong> шашка; в первом ходе дубль 3-3, 4-4 и 6-6 разрешает снять две.</li>" +
        "<li>Кубики играются по максимуму; если оба кубика по отдельности возможны, но не вместе, обязан играть <strong>больший</strong>.</li>" +
        "<li>Сброс разрешён, когда все ваши шашки в доме. Нажатие «Сбросить в дом» доступно для выбранной шашки.</li></ul>" +
        "<h4>Управление</h4><p>Клик по шашке → подсвеченный пункт. Кубики (использованные приглушены) показаны под доской.</p>",
    },
    battleship: {
      title: "Морской бой",
      sub: "10×10 · расстановка и выстрелы",
      html:
        "<h4>Цель</h4><p>Потопите весь флот соперника раньше, чем он найдёт ваши корабли.</p>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Сначала расстановка: 1 четырёхпалубный, 2 трёхпалубных, 3 двухпалубных и 4 однопалубных корабля.</li>" +
        "<li>Корабли не могут касаться друг друга, даже углами.</li>" +
        "<li>Кнопки «Повернуть», «Случайно» и «Очистить» помогают расставить флот; затем «Готов».</li>" +
        "<li>В бою клик по полю соперника — выстрел. Попал — стреляешь снова.</li></ul>" +
        "<h4>Управление</h4><p>Клик по клетке. Красные отметки — попадания, точки — промахи.</p>",
    },
    durak: {
      title: "Дурак",
      sub: "36 или 52 карты · козырь под колодой · 2–6 мест",
      html:
        "<h4>Цель</h4><p>Избавиться от всех карт. Кто остался с картами — «дурак».</p>" +
        "<h4>Раздача</h4><ul>" +
        "<li><strong>Колода:</strong> на 2–4 игроков — 36 карт (6 · 7 · 8 · 9 · 10 · валет · дама · король · туз), на 5–6 игроков — полная, 52 карты (ещё двойка, тройка, четвёрка и пятёрка), иначе шестерым не хватит по шесть карт.</li>" +
        "<li>Каждому по 6 закрытых карт. Следующая карта после раздачи открывается козырем и кладётся <strong>в самый низ колоды</strong> — в раздачу она не попадает и не дублируется.</li>" +
        "<li>Открытую козырную карту забирает тот, кто добирает последнюю карту колоды.</li>" +
        "<li>Первым ходит игрок с младшим козырем на руках (если козырей нет — случайный игрок).</li></ul>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Атакующий кладёт одну карту или несколько карт одного достоинства.</li>" +
        "<li>Защищающийся бьёт каждую карту старшей картой той же масти; козырь — только старшим козырем.</li>" +
        "<li>Подкидывать можно карты достоинств, уже лежащих на столе. Лимит: карты в руке защищающегося на начало хода, не больше 5 в первом отбое и 6 в последующих.</li>" +
        "<li><strong>Перевод</strong> (переводной режим): пока не отбита ни одна карта, защищающийся кладёт карту того же достоинства и передаёт отбой следующему игроку.</li>" +
        "<li>Перевод запрещён на самом первом ходу партии; после перевода карт на столе не должно стать больше, чем карт в руке нового защищающегося (и не больше лимита отбоя).</li>" +
        "<li>Игра один на один: перевод возвращает атаку сопернику — он отбивается, а вы атакуете.</li>" +
        "<li>«Бито» — карты уходят в отбой, атакует бывший защищающийся. «Взять» — защищающийся забирает стол и пропускает ход.</li>" +
        "<li>Добор строго до 6 карт: сначала атакующий, затем остальные, последним — защищающийся.</li></ul>" +
        "<h4>Старшинство</h4><p>6 · 7 · 8 · 9 · 10 · валет · дама · король · туз; в колоде на 52 карты младше шестёрки стоят двойка · тройка · четвёрка · пятёрка. Козырь старше любой некозырной карты.</p>" +
        "<h4>Управление</h4><p>Клик по своей карте — ход или отбой. Кнопки «Взять», «Бито», «Перевод». В переводном режиме кнопка «Перевод» видна всегда, когда вы отбиваетесь: нажмите её и кликните подсвеченную карту. Если перевод недоступен, кнопка неактивна и показывает причину.</p>",
    },
    cvetosbros: {
      title: "Цветосброс",
      sub: "108 карт · 2–8 игроков · цвет или значение · крик «Последняя!»",
      html:
        "<h4>Цель</h4><p>Первым сбросить все карты. Перед последней картой нужно крикнуть «Последняя!».</p>" +
        "<h4>Как играть</h4><ul>" +
        "<li>Каждому раздаётся по 7 карт. Ходить можно картой того же <strong>цвета</strong> или того же <strong>значения</strong>, что верхняя карта сброса.</li>" +
        "<li>Нет подходящей карты — возьмите одну из колоды («Взять»); если она подходит, можно сыграть сразу.</li>" +
        "<li><strong>Пропуск</strong> — соперник теряет ход, <strong>Заворот</strong> — меняет направление.</li>" +
        "<li><strong>+2</strong> — следующий берёт 2 карты и пропускает ход.</li>" +
        "<li><strong>Заказ цвета</strong> — выберите любой цвет. <strong>+4</strong> — выберите цвет, следующий берёт 4 карты.</li></ul>" +
        "<h4>Ценность карт (очки)</h4>" +
        '<table class="rules-table"><thead><tr><th>Карта</th><th>Очки</th></tr></thead><tbody>' +
        "<tr><td>Цифры 0–9</td><td>по номиналу (0 = 0 … 9 = 9)</td></tr>" +
        "<tr><td>Пропуск, Заворот, +2</td><td>20</td></tr>" +
        "<tr><td>Заказ цвета, +4</td><td>50</td></tr></tbody></table>" +
        '<p class="rules-note">В этой версии побеждает тот, кто первым остался без карт. Очки выше — классический подсчёт для турнирных партий.</p>' +
        "<h4>Управление</h4><p>Клик по карте в руке. Для «заказа цвета» и «+4» сначала выберите цвет, потом карту. Кнопка «Последняя!» — когда осталась одна карта.</p>",
    },
    kozel: {
      title: "Козёл",
      sub: "54 карты · джокеры · сменный козырь · штрафы до 12",
      html:
        "<h4>Цель</h4><p>Собрать в своей стопке взяток больше очков, чем соперники. Победитель раунда не получает штрафов, остальным начисляются «глазки». Кто первым наберёт <strong>12 штрафных баллов</strong>, тот «остаётся козлом» и проигрывает партию (порог настраивается при создании стола).</p>" +
        "<h4>Колода и раздача</h4><ul>" +
        "<li>54 карты: от 2 до туза в четырёх мастях плюс красный и чёрный джокеры. Всего в колоде 142 очка.</li>" +
        "<li>Каждому по 6 карт. В середину колоды кладётся открытая карта — она задаёт козырь.</li>" +
        "<li><strong>Смена козыря</strong> (один раз за партию): когда в доборе открытая карта уходит в руку, немедленно открывается следующая и козырь меняется. Если открылся джокер — козырь определяется его цветом либо следующей картой (настройка «Джокер в козыре»).</li></ul>" +
        "<h4>Ход и защита</h4><ul>" +
        "<li><strong>Заход</strong>: активный игрок выкладывает одну или несколько карт одного номинала.</li>" +
        "<li><strong>Перевод</strong>: защитник может положить карту того же номинала и перевести ход на следующего по часовой стрелке — если у того хватает карт на защиту. Джокером переводить нельзя.</li>" +
        "<li><strong>Отбой</strong>: каждая атакующая карта бьётся картой той же масти старше по значению (2 &lt; 3 &lt; … &lt; 10 &lt; В &lt; Д &lt; К &lt; Т) либо любым козырем.</li>" +
        "<li><strong>Джокеры</strong>: некозырный джокер бьёт только карты своего цвета (красный — черви и бубны, чёрный — пики и трефы); козырный джокер (его цвет совпал с цветом козыря) — абсолютная карта, бьёт любую.</li>" +
        "<li>Все карты побиты — отбившийся забирает стол в свою стопку взяток, и следующий заход его.</li>" +
        "<li>Не бьёт — берёт карты стола в стопку и докладывает туда же столько же своих карт в закрытую; ход переходит к следующему по кругу.</li>" +
        "<li>После круга все по очереди добирают до 6 карт, начиная с ходившего.</li></ul>" +
        "<h4>Очки карт</h4>" +
        '<table class="rules-table"><thead><tr><th>Карта</th><th>Очки</th></tr></thead><tbody>' +
        "<tr><td>Джокер, туз</td><td>11</td></tr><tr><td>Десятка</td><td>10</td></tr>" +
        "<tr><td>Король</td><td>4</td></tr><tr><td>Дама</td><td>3</td></tr>" +
        "<tr><td>Валет</td><td>2</td></tr><tr><td>9 … 2</td><td>0</td></tr></tbody></table>" +
        "<p>Штрафы за раунд: победитель — 0, 31+ очков — 2 «глазка», 1–30 — 4, 0 очков — 6. Если у двух и более лидеров одинаковый максимум, штрафы не начисляются, а штрафы следующего раунда удваиваются.</p>" +
        "<h4>Управление</h4><p>Клик по карте в руке — заход либо отбой (подсказка над рукой объясняет, что нужно сделать). Кнопка «Взять взятку» доступна, когда вы защищаетесь.</p>",
    },
    poker: {
      title: "Покер",
      sub: "холдем · омаха · 5-card draw · 2–8 мест · блайнды 10/20 · стек 1000",
      html:
        "<h4>Цель</h4><p>Забрать банк: собрать сильнейшую комбинацию из пяти карт или заставить соперников сбросить карты.</p>" +
        "<h4>Режимы</h4><ul>" +
        "<li><strong>Техасский холдем:</strong> по 2 карманные карты и 5 общих на столе. Комбинация — любые 5 из 7.</li>" +
        "<li><strong>Омаха:</strong> по 4 карманные карты. В комбинации ровно <strong>две</strong> свои и ровно <strong>три</strong> общие.</li>" +
        "<li><strong>5-Card Draw:</strong> по 5 карт, один обмен и второй круг торгов. На большом столе, когда колода кончилась, обмен идёт из отбоя — рука всегда остаётся из пяти карт.</li></ul>" +
        "<h4>Порядок раздачи</h4><ul>" +
        "<li>Малый блайнд 10, большой блайнд 20 (в 5-card draw — анте 10).</li>" +
        "<li>Префлоп: первым говорит игрок слева от большого блайнда, дальше по часовой стрелке.</li>" +
        "<li>Флоп — 3 общие карты, тёрн и ривер — по одной, между ними круги торгов.</li>" +
        "<li>В 5-card draw после первого круга каждый меняет до 5 карт, затем второй круг торгов.</li></ul>" +
        "<h4>Действия</h4><ul>" +
        "<li><strong>Чек</strong> — пропустить ход, если ставок не было. <strong>Колл</strong> — уравнять текущую ставку.</li>" +
        "<li><strong>Рейз</strong> — поднять ставку (минимум на большой блайнд). Ставку можно выбрать ползунком или ввести числом в поле рядом — «Рейз» отправит ровно показанное значение. <strong>Олл-ин</strong> — поставить весь стек.</li>" +
        "<li><strong>Пас</strong> — сбросить карты; банк разыгрывают остальные.</li></ul>" +
        "<h4>Комбинации (от сильной к слабой)</h4>" +
        '<table class="rules-table"><thead><tr><th>Комбинация</th><th>Состав</th></tr></thead><tbody>' +
        "<tr><td>Стрит-флеш</td><td>пять карт одной масти по порядку</td></tr>" +
        "<tr><td>Каре</td><td>четыре карты одного достоинства</td></tr>" +
        "<tr><td>Фулл-хаус</td><td>тройка плюс пара</td></tr>" +
        "<tr><td>Флеш</td><td>пять карт одной масти</td></tr>" +
        "<tr><td>Стрит</td><td>пять по порядку; A-2-3-4-5 — младший стрит</td></tr>" +
        "<tr><td>Сет</td><td>три карты одного достоинства</td></tr>" +
        "<tr><td>Две пары</td><td>две пары разных достоинств</td></tr>" +
        "<tr><td>Пара</td><td>две карты одного достоинства</td></tr>" +
        "<tr><td>Старшая карта</td><td>если ничего старше нет</td></tr></tbody></table>" +
        "<h4>Банк и выбывание</h4><ul>" +
        "<li>Сайд-поты делятся по ставкам: игрок может выиграть только ту часть банка, на которую уравнял.</li>" +
        "<li>Стеки сохраняются между раздачами. Докупки нет: как только фишки закончились, игрок выбывает с результатом «поражение».</li>" +
        "<li>Олл-ин доигрывает раздачу до вскрытия — выбывание фиксируется только после её окончания.</li>" +
        "<li>«Следующая раздача» начинает новый круг; когда за столом остаётся один игрок, партия завершается и на экране показывается итог.</li></ul>" +
        "<h4>Управление</h4><p>Карты в руке кликабельны для обмена в 5-card draw. Кнопки «Пас», «Чек/Колл», «Рейз» и «Олл-ин» — под столом.</p>",
    },
  };

  // Английские версии правил: сервер отдаёт только русские тексты, поэтому
  // перевод живёт рядом с исходником и выбирается в gameRulesHtml().
  const GAME_RULES_EN = {
    tictactoe: {
      title: "Tic-tac-toe",
      sub: "3×3 · line up three of your marks",
      html:
        "<h4>Goal</h4><p>Line up <strong>three of your marks</strong> in a row horizontally, vertically or diagonally before your opponent does.</p>" +
        "<h4>How to play</h4><ul>" +
        "<li>Player “X” moves first, then the moves alternate.</li>" +
        "<li>Click a free cell — your mark is placed there.</li>" +
        "<li>Cells already taken by a mark cannot be selected.</li>" +
        "<li>If all nine cells are filled and nobody has a row, it is a draw.</li></ul>" +
        "<h4>Controls</h4><p>Click a cell on the board. In a game with a bot the bot answers automatically.</p>",
    },
    chess: {
      title: "Chess",
      sub: "classic rules · checkmate and stalemate",
      html:
        "<h4>Goal</h4><p>Checkmate the opponent's king: a check with no defence and no legal moves.</p>" +
        "<h4>How to play</h4><ul>" +
        "<li>Click your piece — the legal squares are highlighted.</li>" +
        "<li>Click a highlighted square to make the move.</li>" +
        "<li>A pawn that reaches the last rank is promoted to a <strong>queen</strong>.</li>" +
        "<li>Castling and en passant are available when the rules allow them.</li>" +
        "<li>No legal moves and no check means stalemate (a draw).</li></ul>" +
        "<h4>Controls</h4><p>Two clicks: piece → square. The selected piece is outlined.</p>",
    },
    checkers: {
      title: "Checkers",
      sub: "capturing is mandatory · kings move in any direction",
      html:
        "<h4>Goal</h4><p>Capture all of the opponent's checkers or leave them without a legal move.</p>" +
        "<h4>How to play</h4><ul>" +
        "<li>Checkers move one square forward diagonally and capture over an opponent's checker.</li>" +
        "<li><strong>Capturing is mandatory</strong>: when a capture exists, an ordinary move is not allowed.</li>" +
        "<li>You can capture in a chain — several captures in one move.</li>" +
        "<li>A checker that reaches the last row becomes a king and moves diagonally in any direction.</li></ul>" +
        "<h4>Controls</h4><p>Click a checker → a highlighted square. For a chain of captures keep choosing the next square.</p>",
    },
    backgammon: {
      title: "Backgammon",
      sub: "long and short · two dice · bear off home",
      html:
        "<h4>Goal</h4><p>Be the first to bring all 15 checkers into your home board and bear them off.</p>" +
        "<h4>Variants</h4><ul>" +
        "<li><strong>Long backgammon:</strong> 15 checkers on the head, all move one way, no hitting, the bar is not used. Choose <code>long</code> in the <em>variant</em> field.</li>" +
        "<li><strong>Short backgammon:</strong> classic 2-5-3-5 setup, hitting and the bar are allowed (<code>short</code>).</li></ul>" +
        "<h4>How to play</h4><ul>" +
        "<li>A move uses <strong>two dice</strong>; a double gives four moves.</li>" +
        "<li>Your own checkers on a point do not block it: you can stack on them and the counter grows.</li>" +
        "<li>Short backgammon: a lone opponent checker is <strong>hit</strong> and goes to the bar; while a checker is on the bar the only move is re-entry into the opponent's home board.</li>" +
        "<li>Long backgammon: <strong>one</strong> checker leaves the head per move; on the first move a 3-3, 4-4 or 6-6 double allows two.</li>" +
        "<li>Dice must be played as far as possible; if both dice are playable separately but not together, the <strong>higher</strong> one must be played.</li>" +
        "<li>Bearing off is allowed once all your checkers are in the home board. The “Bear off” button works for the selected checker.</li></ul>" +
        "<h4>Controls</h4><p>Click a checker → a highlighted point. The dice (used ones are dimmed) are shown under the board.</p>",
    },
    battleship: {
      title: "Battleship",
      sub: "10×10 · deployment and shots",
      html:
        "<h4>Goal</h4><p>Sink the whole enemy fleet before they find your ships.</p>" +
        "<h4>How to play</h4><ul>" +
        "<li>Deploy first: 1 four-deck, 2 three-deck, 3 two-deck and 4 one-deck ships.</li>" +
        "<li>Ships cannot touch each other, not even at the corners.</li>" +
        "<li>The “Rotate”, “Random” and “Clear” buttons help you place the fleet; then press “Ready”.</li>" +
        "<li>In battle click the enemy board to shoot. A hit lets you shoot again.</li></ul>" +
        "<h4>Controls</h4><p>Click a cell. Red marks are hits, dots are misses.</p>",
    },
    durak: {
      title: "Durak",
      sub: "36 or 52 cards · trump under the deck · 2–6 seats",
      html:
        "<h4>Goal</h4><p>Get rid of all your cards. Whoever is left with cards is the “durak” (fool).</p>" +
        "<h4>Dealing</h4><ul>" +
        "<li><strong>Deck:</strong> 36 cards for 2–4 players (6 · 7 · 8 · 9 · 10 · jack · queen · king · ace), the full 52 cards for 5–6 players (plus two, three, four and five), otherwise six players would not get six cards each.</li>" +
        "<li>Everyone gets 6 face-down cards. The next card after the deal is turned up as the trump and placed <strong>at the very bottom of the deck</strong> — it is not dealt and not duplicated.</li>" +
        "<li>The open trump card goes to whoever draws the last card of the deck.</li>" +
        "<li>The player with the lowest trump in hand attacks first (a random player if nobody has a trump).</li></ul>" +
        "<h4>How to play</h4><ul>" +
        "<li>The attacker plays one card or several cards of the same rank.</li>" +
        "<li>The defender beats every card with a higher card of the same suit; a trump can only be beaten by a higher trump.</li>" +
        "<li>You may throw in cards of ranks already on the table. Limit: the defender's cards in hand at the start of the move, at most 5 on the first beat and 6 afterwards.</li>" +
        "<li><strong>Passing on</strong> (passing mode): while no card has been beaten, the defender plays a card of the same rank and passes the defence to the next player.</li>" +
        "<li>Passing on is not allowed on the very first move of the game; after passing on the table must not hold more cards than the new defender has in hand (and not more than the beat limit).</li>" +
        "<li>Head to head: passing on returns the attack to the opponent — they defend and you attack.</li>" +
        "<li>“Bito” — the cards go to the discard and the former defender attacks. “Take” — the defender takes the table and skips the turn.</li>" +
        "<li>Refill strictly up to 6 cards: the attacker first, then the others, the defender last.</li></ul>" +
        "<h4>Ranking</h4><p>6 · 7 · 8 · 9 · 10 · jack · queen · king · ace; in the 52-card deck two · three · four · five rank below six. A trump beats any non-trump card.</p>" +
        "<h4>Controls</h4><p>Click your card to attack or defend. The “Take”, “Bito” and “Pass on” buttons. In passing mode the “Pass on” button is always visible while you defend: press it and click the highlighted card. If passing on is unavailable, the button is disabled and shows the reason.</p>",
    },
    cvetosbros: {
      title: "Colour Shed",
      sub: "108 cards · 2–8 players · colour or value · shout “Last one!”",
      html:
        "<h4>Goal</h4><p>Be the first to shed all your cards. Before the last card you must shout “Last one!”.</p>" +
        "<h4>How to play</h4><ul>" +
        "<li>Everyone gets 7 cards. You may play a card of the same <strong>colour</strong> or the same <strong>value</strong> as the top card of the discard pile.</li>" +
        "<li>No matching card — take one from the deck (“Take”); if it matches, you may play it right away.</li>" +
        "<li><strong>Skip</strong> — the opponent loses a turn, <strong>Reverse</strong> — changes the direction.</li>" +
        "<li><strong>+2</strong> — the next player takes 2 cards and skips a turn.</li>" +
        "<li><strong>Colour order</strong> — pick any colour. <strong>+4</strong> — pick a colour and the next player takes 4 cards.</li></ul>" +
        "<h4>Card values (points)</h4>" +
        '<table class="rules-table"><thead><tr><th>Card</th><th>Points</th></tr></thead><tbody>' +
        "<tr><td>Digits 0–9</td><td>face value (0 = 0 … 9 = 9)</td></tr>" +
        "<tr><td>Skip, Reverse, +2</td><td>20</td></tr>" +
        "<tr><td>Colour order, +4</td><td>50</td></tr></tbody></table>" +
        '<p class="rules-note">In this version the winner is whoever runs out of cards first. The points above are the classic scoring used in tournament play.</p>' +
        "<h4>Controls</h4><p>Click a card in your hand. For “colour order” and “+4” pick the colour first, then the card. The “Last one!” button — when a single card is left.</p>",
    },
    kozel: {
      title: "Kozel",
      sub: "54 cards · jokers · changing trump · penalties up to 12",
      html:
        "<h4>Goal</h4><p>Collect more points in your trick pile than your opponents. The round winner gets no penalties, the others collect “eyes”. Whoever reaches <strong>12 penalty points</strong> first “stays the kozel” (goat) and loses the game (the threshold is set when the table is created).</p>" +
        "<h4>Deck and dealing</h4><ul>" +
        "<li>54 cards: from 2 to ace in four suits plus a red and a black joker. The deck holds 142 points in total.</li>" +
        "<li>Everyone gets 6 cards. An open card is placed in the middle of the deck and sets the trump.</li>" +
        "<li><strong>Trump change</strong> (once per game): when the open card is drawn into a hand, the next card is immediately turned up and the trump changes. If a joker turns up, the trump is defined by its colour or by the next card (the “Joker in trump” setting).</li></ul>" +
        "<h4>Leading and defending</h4><ul>" +
        "<li><strong>Lead</strong>: the active player lays one or several cards of the same rank.</li>" +
        "<li><strong>Passing on</strong>: the defender may play a card of the same rank and pass the move clockwise — if that player has enough cards to defend. A joker cannot be used to pass on.</li>" +
        "<li><strong>Beating</strong>: every attacking card is beaten by a card of the same suit with a higher value (2 &lt; 3 &lt; … &lt; 10 &lt; J &lt; Q &lt; K &lt; A) or by any trump.</li>" +
        "<li><strong>Jokers</strong>: a non-trump joker beats only cards of its colour (red — hearts and diamonds, black — spades and clubs); a trump joker (its colour matching the trump colour) is absolute and beats anything.</li>" +
        "<li>All cards beaten — the defender takes the table into their trick pile and leads next.</li>" +
        "<li>Unable to beat — they take the table cards into the pile and add the same number of their own cards face down; the turn passes clockwise.</li>" +
        "<li>After the round everyone refills up to 6 cards, starting with the player who led.</li></ul>" +
        "<h4>Card points</h4>" +
        '<table class="rules-table"><thead><tr><th>Card</th><th>Points</th></tr></thead><tbody>' +
        "<tr><td>Joker, ace</td><td>11</td></tr><tr><td>Ten</td><td>10</td></tr>" +
        "<tr><td>King</td><td>4</td></tr><tr><td>Queen</td><td>3</td></tr>" +
        "<tr><td>Jack</td><td>2</td></tr><tr><td>9 … 2</td><td>0</td></tr></tbody></table>" +
        "<p>Round penalties: winner — 0, 31+ points — 2 “eyes”, 1–30 — 4, 0 points — 6. If two or more leaders share the maximum, no penalties are given and the next round penalties are doubled.</p>" +
        "<h4>Controls</h4><p>Click a card in your hand to lead or to beat (the hint above the hand explains what to do). The “Take the trick” button is available while you defend.</p>",
    },
    poker: {
      title: "Poker",
      sub: "hold'em · omaha · 5-card draw · 2–8 seats · blinds 10/20 · stack 1000",
      html:
        "<h4>Goal</h4><p>Take the pot: make the strongest five-card hand or force your opponents to fold.</p>" +
        "<h4>Modes</h4><ul>" +
        "<li><strong>Texas hold'em:</strong> 2 hole cards each and 5 community cards on the table. A hand is any 5 of the 7.</li>" +
        "<li><strong>Omaha:</strong> 4 hole cards each. A hand uses exactly <strong>two</strong> of yours and exactly <strong>three</strong> community cards.</li>" +
        "<li><strong>5-Card Draw:</strong> 5 cards each, one exchange and a second betting round. At a big table, once the deck runs out the exchange goes from the discard — the hand always stays at five cards.</li></ul>" +
        "<h4>Dealing order</h4><ul>" +
        "<li>Small blind 10, big blind 20 (ante 10 in 5-card draw).</li>" +
        "<li>Preflop: the player left of the big blind acts first, then clockwise.</li>" +
        "<li>Flop — 3 community cards, then the turn and the river one at a time, with betting rounds in between.</li>" +
        "<li>In 5-card draw, after the first round everyone may exchange up to 5 cards, then the second betting round follows.</li></ul>" +
        "<h4>Actions</h4><ul>" +
        "<li><strong>Check</strong> — skip the turn when there were no bets. <strong>Call</strong> — match the current bet.</li>" +
        "<li><strong>Raise</strong> — increase the bet (at least by the big blind). Choose the bet with the slider or type it in the field next to it — “Raise” sends exactly the shown value. <strong>All-in</strong> — bet the whole stack.</li>" +
        "<li><strong>Fold</strong> — discard your cards; the others play for the pot.</li></ul>" +
        "<h4>Hands (strongest to weakest)</h4>" +
        '<table class="rules-table"><thead><tr><th>Hand</th><th>Composition</th></tr></thead><tbody>' +
        "<tr><td>Straight flush</td><td>five cards of one suit in sequence</td></tr>" +
        "<tr><td>Four of a kind</td><td>four cards of one rank</td></tr>" +
        "<tr><td>Full house</td><td>three of a kind plus a pair</td></tr>" +
        "<tr><td>Flush</td><td>five cards of one suit</td></tr>" +
        "<tr><td>Straight</td><td>five in sequence; A-2-3-4-5 is the lowest straight</td></tr>" +
        "<tr><td>Three of a kind</td><td>three cards of one rank</td></tr>" +
        "<tr><td>Two pair</td><td>two pairs of different ranks</td></tr>" +
        "<tr><td>One pair</td><td>two cards of one rank</td></tr>" +
        "<tr><td>High card</td><td>when nothing stronger is there</td></tr></tbody></table>" +
        "<h4>Pot and elimination</h4><ul>" +
        "<li>Side pots are split by contribution: a player can win only the part of the pot they matched.</li>" +
        "<li>Stacks carry over between hands. There is no rebuy: as soon as the chips are gone, the player is out with a “defeat” result.</li>" +
        "<li>An all-in player stays in the hand until showdown — elimination is recorded only after it ends.</li>" +
        "<li>“Next hand” starts a new round; when a single player remains at the table, the game ends and the result is shown on screen.</li></ul>" +
        "<h4>Controls</h4><p>The cards in your hand are clickable for the exchange in 5-card draw. The “Fold”, “Check/Call”, “Raise” and “All-in” buttons are under the table.</p>",
    },
  };

  function gameRulesHtml(gameId) {
    const item = GAME_RULES[String(gameId || "")] || null;
    if (!item) {
      return null;
    }
    const translated = state.langResolved === "en" ? GAME_RULES_EN[String(gameId || "")] : null;
    return translated || item;
  }

  function showGameRules() {
    const table = state.gameTable;
    if (!table || !ui.gamesRules) {
      return;
    }
    const rules = gameRulesHtml(table.gameId);
    if (!rules) {
      showToast("Для этой игры правила пока не добавлены");
      return;
    }
    state.rulesOpen = true;
    if (ui.gamesRulesTitle) {
      ui.gamesRulesTitle.textContent = rules.title;
    }
    if (ui.gamesRulesSub) {
      ui.gamesRulesSub.textContent = rules.sub;
    }
    if (ui.gamesRulesBody) {
      ui.gamesRulesBody.innerHTML = rules.html;
      ui.gamesRulesBody.scrollTop = 0;
    }
    ui.gamesRules.classList.add("is-open");
    ui.gamesRules.setAttribute("aria-hidden", "false");
    if (ui.gamesRulesClose) {
      ui.gamesRulesClose.focus();
    }
  }

  function hideGameRules() {
    state.rulesOpen = false;
    if (!ui.gamesRules) {
      return;
    }
    ui.gamesRules.classList.remove("is-open");
    ui.gamesRules.setAttribute("aria-hidden", "true");
  }

  // ------------------------------- Фейерверк -------------------------------- //
  const FX_COLORS = ["#5865f2", "#23a55a", "#f0b232", "#da373c", "#eb459e", "#57f287", "#00d4ff"];

  function celebrate() {
    const canvas = ui.fxCanvas;
    if (!canvas || typeof canvas.getContext !== "function") {
      return;
    }
    // В режиме экономии полноэкранный canvas не рисуем: победа видна по столу.
    if (state.perf.active) {
      return;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return;
    }
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const width = window.innerWidth;
    const height = window.innerHeight;
    canvas.width = Math.floor(width * dpr);
    canvas.height = Math.floor(height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    canvas.classList.add("is-active");

    const particles = [];
    let bursts = 3;
    const maxBursts = 7;
    let raf = 0;
    let stopped = false;

    function burst() {
      const x = width * (0.2 + Math.random() * 0.6);
      const y = height * (0.15 + Math.random() * 0.4);
      const color = FX_COLORS[Math.floor(Math.random() * FX_COLORS.length)];
      const count = 46;
      for (let index = 0; index < count; index += 1) {
        const angle = (Math.PI * 2 * index) / count + Math.random() * 0.2;
        const speed = 2.2 + Math.random() * 4.4;
        const tint =
          Math.random() > 0.25
            ? color
            : FX_COLORS[Math.floor(Math.random() * FX_COLORS.length)];
        particles.push({
          x,
          y,
          vx: Math.cos(angle) * speed,
          vy: Math.sin(angle) * speed,
          life: 1,
          decay: 0.008 + Math.random() * 0.012,
          color: tint,
          size: 1.6 + Math.random() * 2.2,
        });
      }
    }

    function stop() {
      if (stopped) {
        return;
      }
      stopped = true;
      if (raf) {
        window.cancelAnimationFrame(raf);
        raf = 0;
      }
      ctx.clearRect(0, 0, width, height);
      canvas.classList.remove("is-active");
    }

    function frame() {
      if (stopped) {
        return;
      }
      ctx.clearRect(0, 0, width, height);
      for (let index = particles.length - 1; index >= 0; index -= 1) {
        const p = particles[index];
        p.x += p.vx;
        p.y += p.vy;
        p.vy += 0.045;
        p.vx *= 0.987;
        p.vy *= 0.987;
        p.life -= p.decay;
        if (p.life <= 0) {
          particles.splice(index, 1);
          continue;
        }
        ctx.globalAlpha = Math.max(0, p.life);
        ctx.strokeStyle = p.color;
        ctx.lineWidth = Math.max(0.7, p.size * p.life * 0.7);
        ctx.beginPath();
        ctx.moveTo(p.x - p.vx * 1.8, p.y - p.vy * 1.8);
        ctx.lineTo(p.x, p.y);
        ctx.stroke();
        ctx.fillStyle = p.color;
        ctx.beginPath();
        ctx.arc(p.x, p.y, Math.max(0.6, p.size * p.life * 0.6), 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.globalAlpha = 1;
      if (bursts < maxBursts && Math.random() < 0.03) {
        burst();
        bursts += 1;
      }
      if (particles.length === 0 && bursts >= maxBursts) {
        stop();
        return;
      }
      raf = window.requestAnimationFrame(frame);
    }

    burst();
    burst();
    burst();
    raf = window.requestAnimationFrame(frame);
    window.setTimeout(stop, 6500);
  }

  // Кто победил: место из состояния либо (для «Дурака») имя без пометки проигравшего.
  function gameYouWon(table, view) {
    const you = Number(view && view.you);
    if (!table || you < 0) {
      return false;
    }
    const winner = view ? view.winner : null;
    if (winner != null) {
      return Number(winner) === you;
    }
    const result = String(table.result || "");
    if (!result) {
      return false;
    }
    const seat = (table.seats || []).find((item) => Number(item.seat) === you);
    const seatName = seat ? String(seat.name || "") : "";
    if (!seatName) {
      return false;
    }
    // В «Дураке» победитель не указан: проигравший назван в итоге партии.
    return result.indexOf(seatName) < 0;
  }

  // Фейерверк запускается один раз на партию и только победителю.
  function maybeCelebrate(table, view) {
    if (!table || !table.finished) {
      return;
    }
    const key = table.id + "|" + String(table.result || "");
    if (state.celebrated === key) {
      return;
    }
    state.celebrated = key;
    if (gameYouWon(table, view)) {
      celebrate();
    }
  }

  function gameSpec(gameId) {
    return state.gamesCatalog.find((item) => item.id === gameId) || null;
  }

  function gameTitle(gameId) {
    const spec = gameSpec(gameId);
    return spec ? spec.title : String(gameId || "Игра");
  }

  // Короткая строка состояния стола: её видно и в шапке стола, и в мини-окне.
  function gameTurnLabel(table, view) {
    if (!table) {
      return "";
    }
    if (table.finished) {
      return table.result ? "Итог: " + table.result : "Партия завершена";
    }
    if (!table.started) {
      return "набор игроков";
    }
    if (table.yourSeat == null) {
      return "вы наблюдаете";
    }
    if (view.turn == null) {
      return "Ждём соперника";
    }
    return Number(view.turn) === Number(table.yourSeat) ? "Твой ход" : "Ход соперника";
  }

  function gameMiniRender() {
    const box = ui.gameMini;
    if (!box) {
      return;
    }
    const table = state.gameTable;
    const show = Boolean(state.gamesOpen && state.gamesMinimized && table);
    box.hidden = !show;
    if (!show) {
      box.classList.remove("is-your-turn");
      return;
    }
    const view = gameStateOf(table);
    setText(ui.gameMiniTitle, gameTitle(table.gameId));
    setText(ui.gameMiniTable, String(table.title || table.id || ""));
    setText(ui.gameMiniStatus, gameTurnLabel(table, view));
    const yourTurn = Boolean(
      table.started &&
        !table.finished &&
        table.yourSeat != null &&
        view.turn != null &&
        Number(view.turn) === Number(table.yourSeat)
    );
    box.classList.toggle("is-your-turn", yourTurn);
  }

  // Свернуть зал в мини-окно: стол продолжает жить и опрашиваться, а игрок
  // видит чат и комнату. Возврат — кнопкой «Развернуть» или клавишей G.
  function minimizeGames() {
    if (!state.gamesOpen || (!state.gameTable && !ui.gamesScreen?.classList.contains("is-cinema-overlay")) || !ui.gamesScreen) {
      return;
    }
    state.gamesMinimized = true;
    ui.gamesScreen.classList.add("is-minimized");
    ui.gamesScreen.setAttribute("aria-hidden", "true");
    hideGameRules();
    if (state.inCall) {
      restoreChatAfterWorkspace();
    }
    gameMiniRender();
    if (ui.gameMiniExpand) {
      ui.gameMiniExpand.focus();
    }
  }

  function expandGames() {
    if (!state.gamesOpen) {
      openGames();
      return;
    }
    state.gamesMinimized = false;
    if (ui.gamesScreen) {
      ui.gamesScreen.classList.remove("is-minimized");
      ui.gamesScreen.setAttribute("aria-hidden", "false");
    }
    if (state.inCall) {
      collapseChatForWorkspace();
    }
    gameMiniRender();
  }

  function toggleGames() {
    if (state.gamesOpen && state.gamesMinimized) {
      expandGames();
    } else if (state.gamesOpen) {
      closeGames();
    } else {
      openGames();
    }
  }

  // --------------------- Партия в отдельном окне ---------------------------- //
  // На компьютере кнопка «В окно» открывает партию в отдельном компактном
  // окне поверх всех окон (pywebview создаёт второе окно на этот же адрес с
  // флагами ?mini=1&table=…): ходы видны, пока игрок занят другими делами.
  // На смартфоне и в браузере отдельного окна нет — там та же кнопка, как и
  // раньше, сворачивает зал в карточку мини-окна на странице.
  function gamesMiniApi() {
    const api = desktopApi();
    if (api && typeof api.open_game_mini === "function") {
      return api;
    }
    return null;
  }

  function gamesMiniNativeAvailable() {
    return Boolean(gamesMiniApi());
  }

  // Подпись кнопки в шапке зала: на компьютере она открывает окно, поэтому
  // подпись честно говорит, что получит игрок.
  function gamesMinButtonLabel() {
    if (!ui.gamesMinBtn) {
      return;
    }
    const label = ui.gamesMinBtn.querySelector(".games-min-label");
    if (ui.gamesScreen?.classList.contains("is-cinema-overlay")) {
      setText(label, "Свернуть");
      ui.gamesMinBtn.setAttribute("title", "Свернуть игры и вернуться к фильму");
      ui.gamesMinBtn.setAttribute("aria-label", "Свернуть игры и вернуться к фильму");
      ui.gamesMinBtn.disabled = false;
    } else if (gamesMiniNativeAvailable()) {
      setText(label, "В окно");
      ui.gamesMinBtn.setAttribute("title", "Открыть игровой зал в отдельном окне поверх всех окон");
      ui.gamesMinBtn.setAttribute("aria-label", "Открыть игровой зал в отдельном окне поверх всех окон");
      // В окне открывается и зал без стола: выбирать игру можно и там.
      ui.gamesMinBtn.disabled = false;
    } else {
      setText(label, "Свернуть");
      ui.gamesMinBtn.setAttribute("title", "Свернуть игру в мини-окно");
      ui.gamesMinBtn.setAttribute("aria-label", "Свернуть игру в мини-окно");
      // Сворачивать в карточку можно только открытый стол.
      ui.gamesMinBtn.disabled = !state.gameTable && !ui.gamesScreen?.classList.contains("is-cinema-overlay");
    }
  }

  // Открывает отдельное окно поверх всех окон: стол, если он открыт, иначе —
  // игровой зал целиком (выбор игры, создание стола, список столов).
  function openGameMiniWindow() {
    const api = gamesMiniApi();
    if (!api) {
      return false;
    }
    const table = state.gameTable;
    const tableId = table && table.id ? String(table.id) : "";
    state.gamesMiniNative = tableId;
    state.gamesMiniLobby = !tableId;
    const fail = () => {
      state.gamesMiniNative = "";
      state.gamesMiniLobby = false;
      if (state.cinemaOpen) {
        showGamesPanel(true);
      } else {
        showGamesPanel(false);
      }
    };
    Promise.resolve(
      api.open_game_mini(
        tableId,
        tableId ? String(table.title || "") : "",
        gamesPeerId(),
        gamesPlayerName(),
        roomBase()
      )
    )
      .then((opened) => {
        if (!opened) {
          fail();
          return;
        }
        showToast(
          tableId ? "Партия открыта в отдельном окне" : "Игровой зал открыт в отдельном окне"
        );
      })
      .catch(fail);
    return true;
  }

  function onGamesMinClick() {
    gamesMinButtonLabel();
    if (ui.gamesScreen?.classList.contains("is-cinema-overlay")) {
      minimizeGames();
      return;
    }
    if (gamesMiniNativeAvailable()) {
      openGameMiniWindow();
      return;
    }
    minimizeGames();
  }

  // Окно партии больше не нужно: игрок вышел из-за стола, стол закрыт или
  // игрок вернулся в зал.
  function closeGameMiniWindow(tableId) {
    const api = gamesMiniApi();
    const id = String(tableId || "");
    if (!api || !id || typeof api.close_game_mini !== "function") {
      return;
    }
    if (state.gamesMiniNative === id) {
      state.gamesMiniNative = "";
    }
    Promise.resolve(api.close_game_mini(id)).catch(() => null);
  }

  // Окно партии могли закрыть крестиком: сверяем список открытых окон, когда
  // главное окно снова получает фокус. Иначе звуки партии в главном окне так
  // и остались бы выключенными («их играет отдельное окно»).
  function gamesMiniSync() {
    const api = gamesMiniApi();
    if (!api || typeof api.mini_windows !== "function") {
      return;
    }
    Promise.resolve(api.mini_windows())
      .then((list) => {
        const open = Array.isArray(list) ? list.map((item) => String(item)) : [];
        if (state.gamesMiniNative && open.indexOf(state.gamesMiniNative) < 0) {
          state.gamesMiniNative = "";
        }
        // Окно игрового зала живёт под ключом "lobby": закрыли его — забываем.
        if (state.gamesMiniLobby && open.indexOf("lobby") < 0) {
          state.gamesMiniLobby = false;
        }
      })
      .catch(() => null);
  }

  // «В зал» в окне партии: окно закрывается, главное окно поднимается наверх.
  function gameMiniToMain() {
    const key = gameMiniKey();
    if (key && gameMiniApiCall("mini_to_main", String(key))) {
      return;
    }
    if (state.gameMiniWindow) {
      window.close();
    }
  }

  async function openGames() {
    if (state.gamesOpen && state.gamesMinimized) {
      expandGames();
      return;
    }
    if (state.cinemaOpen) {
      // Полноэкранное видео перекрывает отдельное окно. Выходим из полного
      // экрана без остановки видео и без команд остальным участникам.
      if (state.cinemaFullscreen) {
        await exitCinemaFullscreen();
      }
      if (gamesMiniNativeAvailable() && openGameMiniWindow()) {
        return;
      }
      showGamesPanel(true);
      return;
    }
    showGamesPanel(false);
  }

  function showGamesPanel(cinemaOverlay) {
    state.gamesOpen = true;
    state.gamesMinimized = false;
    if (ui.gamesScreen) {
      ui.gamesScreen.classList.toggle("is-cinema-overlay", Boolean(cinemaOverlay));
      ui.gamesScreen.classList.remove("is-minimized");
      ui.gamesScreen.classList.add("is-open");
      ui.gamesScreen.setAttribute("aria-hidden", "false");
    }
    if (ui.gamesToggleBtn) {
      ui.gamesToggleBtn.classList.add("is-active");
    }
    gamesMinButtonLabel();
    gamesMiniSync();
    refreshGames();
    // Чат сворачивается только в комнате: из главного меню сворачивать нечего.
    if (state.inCall) {
      collapseChatForWorkspace();
    }
    if (!state.inCall && !state.cinemaSolo) {
      // Игровой зал открывается и без комнаты: столы и боты живут на локальном
      // сервере, а gamesPeerId() выдаёт solo-идентификатор из localStorage.
      showToast("Комнаты нет — доступны игры с ботами");
    }
    // На телефоне каталог — горизонтальная лента под шапкой: заголовок «Выбор
    // игры» скрыт, поэтому details держим раскрытым всегда.
    if (window.innerWidth <= 768 && ui.gamesScreen) {
      const picker = ui.gamesScreen.querySelector(".games-picker");
      if (picker && !picker.hasAttribute("open")) {
        picker.setAttribute("open", "");
      }
    }
  }

  function closeGames() {
    if (state.gameMiniWindow) {
      // В окне партии «Закрыть» закрывает само окно, а не экран внутри него.
      gameMiniCloseWindow();
      return;
    }
    state.gamesOpen = false;
    state.gamesMinimized = false;
    gamePollStop();
    if (ui.gamesScreen) {
      ui.gamesScreen.classList.remove("is-open", "is-minimized", "is-cinema-overlay");
      ui.gamesScreen.setAttribute("aria-hidden", "true");
    }
    gameMiniRender();
    if (ui.gamesToggleBtn) {
      ui.gamesToggleBtn.classList.remove("is-active");
    }
    state.gameSelection = null;
    state.gameTransfer = false;
    state.gameCvetColorCard = null;
    hideGameRules();
    if (state.inCall) {
      restoreChatAfterWorkspace();
    }
  }

  async function refreshGames() {
    try {
      const data = await gamesApi("");
      if (data && Array.isArray(data.games)) {
        state.gamesCatalog = data.games;
      }
      state.gamesTables = (data && data.tables) || [];
      if (state.gameTable && state.gameTable.id) {
        // Номер стола запоминаем до запроса: пока он летел, могли создать
        // другой стол, и ответ по старому не должен затирать новый.
        const wanted = state.gameTable.id;
        try {
          const fresh = await gamesApi(
            "/tables/" + encodeURIComponent(wanted) + "?peer=" + encodeURIComponent(gamesPeerId())
          );
          if (state.gameTable && state.gameTable.id === wanted) {
            state.gameTable = fresh;
          }
        } catch (err) {
          if (state.gameTable && state.gameTable.id === wanted) {
            state.gameTable = null;
          }
        }
      }
      const lobbyError = data && data.error ? " · " + data.error : "";
      setText(ui.gamesSubtitle, "Столов: " + state.gamesTables.length + lobbyError);
      state.gamesTablesSig = JSON.stringify(state.gamesTables);
      renderGamesLobby();
      renderGameTable();
    } catch (err) {
      showToast("Игры недоступны: " + err.message);
    }
  }

  async function refreshGameLobby() {
    try {
      const data = await gamesApi("");
      if (data && Array.isArray(data.games) && data.games.length) {
        state.gamesCatalog = data.games;
      }
      state.gamesTables = (data && data.tables) || [];
      const lobbyError = data && data.error ? " · " + data.error : "";
      setText(ui.gamesSubtitle, "Столов: " + state.gamesTables.length + lobbyError);
      state.gamesTablesSig = JSON.stringify(state.gamesTables);
      renderGamesLobby();
    } catch (err) {
      showToast("Список столов недоступен: " + err.message);
    }
  }

  function ensureGameForm() {
    const spec = gameSpec(state.gameForm.gameId);
    if (!spec) {
      return null;
    }
    const form = state.gameForm;
    const min = Number(spec.min) || 2;
    const max = Number(spec.max) || 2;
    if (!form.players || form.players < min || form.players > max) {
      form.players = max;
    }
    if (form.bots == null || form.bots < 0 || form.bots > form.players - 1) {
      form.bots = Math.max(0, form.players - 1);
    }
    if (GAME_BOT_LEVELS.indexOf(String(form.botLevel || "")) < 0) {
      form.botLevel = "medium";
    }
    const options = {};
    (spec.options || []).forEach((option) => {
      const choices = option.choices || [];
      const allowed = choices.map((choice) => String(choice.value));
      const raw =
        form.options && form.options[option.key] != null ? String(form.options[option.key]) : String(option.default);
      options[option.key] = allowed.indexOf(raw) >= 0 ? raw : String(option.default);
    });
    form.options = options;
    return spec;
  }

  function renderGamesLobby() {
    renderGamesCatalog();
    renderGameTables();
  }

  // Эмблемы игр для плиток каталога и панели настройки: контурные SVG 24×24,
  // которые наследуют цвет акцента игры через currentColor.
  const GAME_CARD_ART = {
    tictactoe:
      '<path d="M9 3v18M15 3v18M3 9h18M3 15h18"/>' +
      '<path d="M4.4 4.4l2.4 2.4M6.8 4.4L4.4 6.8"/>' +
      '<circle cx="18" cy="18" r="1.9"/>',
    chess:
      '<circle cx="12" cy="5.4" r="2.2"/>' +
      '<path d="M9.5 12.8c0-2.1 1.1-3.6 2.5-3.6s2.5 1.5 2.5 3.6"/>' +
      '<path d="M8 15.6h8M6.6 19.2h10.8"/>',
    checkers:
      '<circle cx="8" cy="15" r="4.3"/>' +
      '<circle cx="16" cy="9" r="4.3"/>' +
      '<circle cx="8" cy="15" r="1.5"/>' +
      '<circle cx="16" cy="9" r="1.5"/>',
    backgammon:
      '<path d="M3.6 4.2l4.2 8-4.2 8z"/>' +
      '<path d="M20.4 4.2l-4.2 8 4.2 8z"/>' +
      '<path d="M12 4.2l3.4 8-3.4 8-3.4-8z"/>',
    battleship:
      '<circle cx="12" cy="12" r="6.8"/>' +
      '<path d="M12 2.2v3.4M12 18.4v3.4M2.2 12h3.4M18.4 12h3.4"/>' +
      '<circle cx="12" cy="12" r="2.1"/>',
    durak:
      '<rect x="3.4" y="7" width="9.2" height="12.6" rx="2"/>' +
      '<rect x="11.4" y="4.4" width="9.2" height="12.6" rx="2"/>' +
      '<path d="M14.4 8.2l3.2 3.2M17.6 8.2l-3.2 3.2"/>',
    cvetosbros:
      '<circle cx="12" cy="7" r="2.5"/>' +
      '<circle cx="7.4" cy="11.4" r="2.5"/>' +
      '<circle cx="16.6" cy="11.4" r="2.5"/>' +
      '<path d="M12 13.2v3.4"/>' +
      '<path d="M8.6 20.2c1.7-1.7 5.1-1.7 6.8 0"/>',
    kozel:
      '<circle cx="12" cy="13.6" r="4.4"/>' +
      '<path d="M8.5 9.6C6.9 7.2 6.9 4.8 8.7 3.6"/>' +
      '<path d="M15.5 9.6c1.6-2.4 1.6-4.8-.2-6"/>' +
      '<circle cx="10.4" cy="12.8" r=".9"/>' +
      '<circle cx="13.6" cy="12.8" r=".9"/>' +
      '<path d="M10.6 16.4c.9.6 1.9.6 2.8 0"/>',
    poker:
      '<path d="M12 3.2c2.6 3 5.4 5 5.4 7.9a3.4 3.4 0 01-5.4 2.7 3.4 3.4 0 01-5.4-2.7c0-2.9 2.8-4.9 5.4-7.9z"/>' +
      '<path d="M9.4 13.4c.6 2.2 1.4 3.5 2.6 4.7 1.2-1.2 2-2.5 2.6-4.7"/>' +
      '<path d="M9.4 20.6h5.2"/>',
    default: '<circle cx="12" cy="12" r="7.4"/><path d="M12 8.2v1.6M12 12v4.2"/>',
  };

  function gameCardArt(gameId) {
    const body = GAME_CARD_ART[String(gameId || "")] || GAME_CARD_ART.default;
    return (
      '<svg class="game-emblem-svg" viewBox="0 0 24 24" fill="none" stroke="currentColor"' +
      ' stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"' +
      ' aria-hidden="true" focusable="false">' +
      body +
      "</svg>"
    );
  }

  function renderGamesCatalog() {
    if (!ui.gamesCatalog) {
      return;
    }
    if (!state.gameForm.gameId && state.gamesCatalog.length) {
      state.gameForm.gameId = String(state.gamesCatalog[0].id || "");
      state.gameForm.players = 0;
      state.gameForm.bots = 0;
      state.gameForm.options = {};
      ensureGameForm();
    }
    const selected = state.gameForm.gameId;
    let catalogHtml = '<p class="games-placeholder">Каталог игр недоступен.</p>';
    if (state.gamesCatalog.length) {
      catalogHtml = state.gamesCatalog
        .map((spec) => {
          const players =
            Number(spec.min) === Number(spec.max) ? String(spec.min) : spec.min + "–" + spec.max;
          const isSelected = spec.id === selected;
          return (
            '<button class="game-card' +
            (isSelected ? " is-selected" : "") +
            '" type="button" data-game="' +
            gamesEsc(spec.id) +
            '" aria-pressed="' +
            (isSelected ? "true" : "false") +
            '" title="' +
            gamesEsc(spec.title) +
            '">' +
            '<span class="game-card-emblem" aria-hidden="true">' +
            gameCardArt(spec.id) +
            "</span>" +
            '<span class="game-card-title">' +
            gamesEsc(spec.title) +
            "</span>" +
            '<span class="game-card-meta">Игроков: ' +
            players +
            "</span>" +
            "</button>"
          );
        })
        .join("");
    }
    setHtml(ui.gamesCatalog, catalogHtml);
    const pickerHint = document.querySelector(".games-picker-hint");
    if (pickerHint) {
      pickerHint.textContent = state.gamesCatalog.length
        ? state.gamesCatalog.length + " настольных игр"
        : "каталог недоступен";
    }
    renderGameCreate();
  }

  function renderGameCreate() {
    if (!ui.gamesCreate) {
      return;
    }
    const spec = ensureGameForm();
    if (!spec) {
      setHtml(ui.gamesCreate, '<p class="games-placeholder">Выберите игру выше.</p>');
      return;
    }
    const form = state.gameForm;
    const min = Number(spec.min) || 2;
    const max = Number(spec.max) || 2;
    const playerOptions = [];
    for (let value = min; value <= max; value += 1) {
      playerOptions.push(
        '<option value="' + value + '"' + (value === form.players ? " selected" : "") + ">" + value + "</option>"
      );
    }
    const botOptions = [];
    for (let value = 0; value < form.players; value += 1) {
      botOptions.push(
        '<option value="' + value + '"' + (value === form.bots ? " selected" : "") + ">" + value + "</option>"
      );
    }
    const botLevelOptions = GAME_BOT_LEVELS.map(
      (level) =>
        '<option value="' +
        level +
        '"' +
        (String(form.botLevel) === level ? " selected" : "") +
        ">" +
        GAME_BOT_LEVEL_LABELS[level] +
        "</option>"
    ).join("");
    const optionRows = (spec.options || [])
      .map((option) => {
        const choices = (option.choices || [])
          .map(
            (choice) =>
              '<option value="' +
              gamesEsc(choice.value) +
              '"' +
              (String(choice.value) === String(form.options[option.key]) ? " selected" : "") +
              ">" +
              gamesEsc(choice.label || choice.value) +
              "</option>"
          )
          .join("");
        return (
          '<label class="game-field"><span>' +
          gamesEsc(option.label || option.key) +
          "</span>" +
          '<select class="input select small" data-option="' +
          gamesEsc(option.key) +
          '">' +
          choices +
          "</select></label>"
        );
      })
      .join("");
    setHtml(
      ui.gamesCreate,
      '<div class="games-create-card" data-game="' +
      gamesEsc(spec.id) +
      '">' +
      '<header class="games-create-head">' +
      '<span class="games-create-emblem" aria-hidden="true">' +
      gameCardArt(spec.id) +
      "</span>" +
      '<div class="games-create-titles">' +
      "<strong>" +
      gamesEsc(spec.title) +
      "</strong>" +
      '<span class="games-hint">' +
      gamesEsc(spec.tagline || "") +
      "</span>" +
      "</div></header>" +
      '<div class="games-create-fields">' +
      '<label class="game-field"><span>Игроков</span>' +
      '<select class="input select small" data-field="players">' +
      playerOptions.join("") +
      "</select></label>" +
      '<label class="game-field"><span>Ботов</span>' +
      '<select class="input select small" data-field="bots">' +
      botOptions.join("") +
      "</select></label>" +
      '<label class="game-field"><span>Сложность ботов</span>' +
      '<select class="input select small" data-field="level">' +
      botLevelOptions +
      "</select></label>" +
      optionRows +
      "</div>" +
      '<div class="games-create-actions">' +
      '<button class="btn primary tiny" type="button" data-act="create-table">Создать стол</button>' +
      '<button class="btn ghost tiny" type="button" data-act="quick-table">Играть с ботами</button>' +
      "</div></div>"
    );
  }

  function renderGameTables() {
    if (!ui.gamesTables) {
      return;
    }
    if (!state.gamesTables.length) {
      setHtml(ui.gamesTables, '<p class="games-placeholder">Столов пока нет — создайте первый.</p>');
      return;
    }
    setHtml(
      ui.gamesTables,
      state.gamesTables
      .map((item) => {
        const active = state.gameTable && state.gameTable.id === item.id;
        return (
          '<button class="game-table-row' +
          (active ? " is-active" : "") +
          '" type="button" data-table="' +
          gamesEsc(item.id) +
          '">' +
          '<span class="game-table-name">' +
          gamesEsc(item.title) +
          "</span>" +
          '<span class="game-table-meta">' +
          gamesEsc(gameTitle(item.gameId)) +
          " · люди " +
          item.humans +
          "/" +
          item.seats +
          " · боты " +
          item.bots +
          "</span>" +
          '<span class="game-table-state">' +
          (item.started ? "идёт" : "набор") +
          "</span>" +
          "</button>"
        );
      })
      .join("")
    );
  }

  async function openGameTable(tableId) {
    if (!tableId) {
      return;
    }
    state.gameSelection = null;
    state.gameTransfer = false;
    state.gameCvetColorCard = null;
    state.gamePlacement = null;
    state.gameDraw = [];
    resetGameRaise();
    state.gameTrumpPrev = null;
    state.gameDetached = "";
    try {
      const table = await gamesApi(
        "/tables/" + encodeURIComponent(tableId) + "?peer=" + encodeURIComponent(gamesPeerId())
      );
      if (!table || !table.id) {
        throw new Error("Стол не найден");
      }
      state.gameTable = table;
      if (state.gameMiniWindow) {
        // В окне партии стол опрашивает опрос окна: второй (gamePollStart)
        // здесь не нужен, иначе стол дёргался бы дважды.
        state.gameMiniTable = String(table.id);
        state.gameMiniSig = JSON.stringify(table);
        gameMiniLobbyPollStop();
      }
      renderGamesLobby();
      renderGameTable();
      if (state.gameMiniWindow) {
        gameMiniPollStart();
      } else {
        gamePollStart(table.id);
      }
    } catch (err) {
      showToast("Стол недоступен: " + err.message);
      gamePollStop();
      state.gameTable = null;
      renderGameTable();
    }
  }

  // --------------------- опрос стола без комнаты ------------------------ //
  // В комнате состояние стола приходит сообщением game-table: сервер рассылает
  // его после каждого хода бота. В «Играх без комнаты» сокета нет, поэтому
  // открытый стол опрашиваем сами — иначе ходы ботов не видны до следующего
  // действия игрока.
  const GAME_POLL_MS = 800;
  const GAME_POLL_ERRORS = 3;

  function gamePollStop() {
    if (state.gamePoll.timer) {
      clearTimeout(state.gamePoll.timer);
    }
    state.gamePoll.id = "";
    state.gamePoll.timer = 0;
    state.gamePoll.sig = "";
    state.gamePoll.errors = 0;
    state.gamePoll.active = false;
  }

  function gamePollStart(tableId) {
    const id = tableId ? String(tableId) : "";
    if (!id || state.inCall) {
      gamePollStop();
      return;
    }
    if (state.gamePoll.id === id && state.gamePoll.active) {
      return;
    }
    gamePollStop();
    state.gamePoll.id = id;
    state.gamePoll.active = true;
    state.gamePoll.sig =
      state.gameTable && state.gameTable.id === id ? JSON.stringify(state.gameTable) : "";
    state.gamePoll.timer = setTimeout(gamePollTick, GAME_POLL_MS);
  }

  // Опрос стола после действия: в окне партии стол опрашивает опрос окна
  // (?mini=1), иначе — обычный опрос без комнаты.
  function gamePollResume() {
    const table = state.gameTable;
    const id = table && table.id ? String(table.id) : "";
    if (!state.gameMiniWindow) {
      gamePollStart(id);
      return;
    }
    if (!id) {
      state.gameMiniTable = "";
      state.gameMiniSig = "";
      gameMiniPollStop();
      gameMiniLobbyPollStart();
      return;
    }
    state.gameMiniTable = id;
    state.gameMiniSig = JSON.stringify(table);
    gameMiniLobbyPollStop();
    gameMiniPollStart();
  }

  async function gamePollTick() {
    const id = state.gamePoll.id;
    state.gamePoll.timer = 0;
    if (!id) {
      return;
    }
    // В комнате состоянием заведует WebSocket, а закрытый стол опрашивать нечего.
    if (state.inCall || !state.gameTable || state.gameTable.id !== id) {
      gamePollStop();
      return;
    }
    let fresh = null;
    try {
      fresh = await gamesApi(
        "/tables/" + encodeURIComponent(id) + "?peer=" + encodeURIComponent(gamesPeerId())
      );
    } catch (err) {
      fresh = null;
    }
    // Пока летел запрос, игрок мог нажать «К списку» или открыть другой стол.
    if (state.gamePoll.id !== id || !state.gameTable || state.gameTable.id !== id) {
      return;
    }
    if (!fresh || !fresh.id) {
      state.gamePoll.errors += 1;
      if (state.gamePoll.errors >= GAME_POLL_ERRORS) {
        // Стол закрыли: убираем его из интерфейса, как это делает WebSocket.
        gamePollStop();
        state.gameTable = null;
        renderGameTable();
        refreshGameLobby();
        return;
      }
    } else {
      state.gamePoll.errors = 0;
      const sig = JSON.stringify(fresh);
      if (sig !== state.gamePoll.sig) {
        state.gamePoll.sig = sig;
        state.gameTable = fresh;
        // Выбор фишки, карты и ставка живут в state, поэтому опрос их не сбрасывает.
        renderGameTable();
      }
    }
    if (state.gamePoll.id === id) {
      state.gamePoll.timer = setTimeout(gamePollTick, GAME_POLL_MS);
    }
  }

  function onGamesTables(message) {
    if (Array.isArray(message.games) && message.games.length && !state.gamesCatalog.length) {
      state.gamesCatalog = message.games;
    }
    state.gamesTables = Array.isArray(message.tables) ? message.tables : [];
    setText(ui.gamesSubtitle, "Столов: " + state.gamesTables.length);
    // Рассылка приходит после каждого хода ботов (раз в 1–3 с). Если список
    // столов не изменился, лобби не перерисовываем: иначе открытый список
    // выбора в настройках игры закрывался сам, а клики по кнопкам терялись.
    const sig = JSON.stringify(state.gamesTables);
    if (sig === state.gamesTablesSig) {
      return;
    }
    state.gamesTablesSig = sig;
    renderGamesLobby();
  }

  function onGameTable(message) {
    const table = message.table || null;
    if (!table) {
      if (state.gameTable && (!message.tableId || state.gameTable.id === message.tableId)) {
        // Стол закрыли на сервере: окно партии тоже закрываем.
        closeGameMiniWindow(message.tableId || state.gameTable.id);
        state.gameTable = null;
        renderGameTable();
      }
      if (message.tableId && state.gameDetached === message.tableId) {
        state.gameDetached = "";
      }
      return;
    }
    if (state.gameTable && state.gameTable.id === table.id) {
      state.gameTable = table;
      renderGameTable();
      return;
    }
    // Открытый стол не подменяем: чужие и устаревшие рассылки (например, от
    // прежнего стола, где ещё играют боты) приходили позже создания нового
    // стола и возвращали игрока назад.
    if (state.gameTable) {
      return;
    }
    // От стола, от которого игрок отошёл «К списку», сами не возвращаемся:
    // открыть его снова можно только из списка столов.
    if (state.gameDetached && state.gameDetached === table.id) {
      return;
    }
    const mine = Array.isArray(table.seats) && table.seats.some((seat) => seat.you);
    if (mine || !state.gameTable) {
      state.gameTable = table;
      renderGameTable();
    }
  }

  function gameStateOf(table) {
    return table && table.state ? table.state : {};
  }

  function gameSeatName(table, seat) {
    const list = (table && table.seats) || [];
    const found = list.find((item) => Number(item.seat) === Number(seat));
    return found ? found.name : "место " + (Number(seat) + 1);
  }

  function gameIsHost(table) {
    return Boolean(table.hostId) && table.hostId === gamesPeerId();
  }

  // Карточные игры рисуют места вокруг стола (кресла), остальные — списком.
  const GAME_CARD_GAMES = ["durak", "kozel", "poker"];

  // -------------------- Анимации ходов в настольных играх ------------------- //
  // Доски перерисовываются целиком (setHtml), поэтому «перелет» фишки считается
  // по снимку прошлой раскладки: элементы с data-anim-key либо летят из старого
  // места в новое (FLIP), либо коротко «выскакивают» как только что появившиеся.
  // Системная настройка «уменьшить движение» отключает всё это на корню.
  function gameAnimReduced() {
    return (
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches
    );
  }

  function gameAnimRects(host) {
    const map = new Map();
    if (!host) {
      return map;
    }
    host.querySelectorAll("[data-anim-key]").forEach((el) => {
      const key = el.getAttribute("data-anim-key");
      if (!key || map.has(key)) {
        return;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width < 2 || rect.height < 2) {
        return;
      }
      map.set(key, {
        x: rect.left + rect.width / 2,
        y: rect.top + rect.height / 2,
        w: rect.width,
        h: rect.height,
      });
    });
    return map;
  }

  function gameAnimSlide(el, dx, dy, duration) {
    if (!el || typeof el.animate !== "function" || (Math.abs(dx) < 1 && Math.abs(dy) < 1)) {
      return;
    }
    el.animate(
      [
        { transform: "translate(" + dx + "px, " + dy + "px)" },
        { transform: "translate(0px, 0px)" },
      ],
      { duration: duration || 220, easing: "cubic-bezier(0.22, 0.75, 0.3, 1)" }
    );
  }

  // Пролёт призрака шашки между пунктами нардов: сама доска остаётся на месте,
  // поэтому поверх стола летит временная фишка.
  function gameAnimGhost(fromRect, toRect, dark) {
    if (!fromRect || !toRect || !document.body || typeof document.body.animate !== "function") {
      return;
    }
    const w = Math.max(6, Number(fromRect.w) || 12);
    const h = Math.max(6, Number(fromRect.h) || 12);
    const ghost = document.createElement("span");
    ghost.className = "bg-checker game-ghost" + (dark ? " is-dark" : "");
    ghost.style.left = fromRect.x - w / 2 + "px";
    ghost.style.top = fromRect.y - h / 2 + "px";
    ghost.style.width = w + "px";
    ghost.style.height = h + "px";
    document.body.appendChild(ghost);
    const drop = () => {
      if (ghost.parentNode) {
        ghost.parentNode.removeChild(ghost);
      }
    };
    const anim = ghost.animate(
      [
        { transform: "translate(0px, 0px)", opacity: 1 },
        {
          transform:
            "translate(" + (toRect.x - fromRect.x) + "px, " + (toRect.y - fromRect.y) + "px)",
          opacity: 1,
        },
      ],
      { duration: 260, easing: "cubic-bezier(0.22, 0.75, 0.3, 1)" }
    );
    if (anim && anim.finished && typeof anim.finished.then === "function") {
      anim.finished.then(drop).catch(drop);
    } else {
      window.setTimeout(drop, 320);
    }
  }

  // Откуда и куда ушла фишка: сравниваем прошлую раскладку с новой.
  function gameAnimCountDiff(prev, now) {
    if (!prev || !now || prev.length !== now.length) {
      return null;
    }
    let to = -1;
    for (let index = 0; index < now.length; index += 1) {
      const before = Number(prev[index]) || 0;
      const after = Number(now[index]) || 0;
      if (before === after) {
        continue;
      }
      const grew = Math.abs(after) > Math.abs(before);
      const flipped =
        before !== 0 &&
        after !== 0 &&
        Math.sign(before) !== Math.sign(after) &&
        Math.abs(after) >= Math.abs(before);
      if (grew || flipped) {
        to = index;
        break;
      }
    }
    if (to < 0) {
      return null;
    }
    const sign = Math.sign(Number(now[to]) || 0);
    let from = -1;
    for (let index = 0; index < now.length; index += 1) {
      if (index === to) {
        continue;
      }
      const before = Number(prev[index]) || 0;
      const after = Number(now[index]) || 0;
      if (Math.abs(before) > Math.abs(after) && Math.sign(before) === sign) {
        from = index;
        break;
      }
    }
    return from >= 0 ? { from: from, to: to } : null;
  }

  function gameAnimMoveInfo(table, view, prevSeen) {
    const gameId = String((table && table.gameId) || "");
    if (gameId === "chess") {
      const last = view.last && typeof view.last === "object" ? view.last : null;
      return {
        gameId: gameId,
        fromSq: last && last.from ? String(last.from) : "",
        toSq: last && last.to ? String(last.to) : "",
        from: -1,
        to: -1,
        dice: "",
      };
    }
    if (gameId === "checkers") {
      const board = Array.isArray(view.board) ? view.board.map(Number) : [];
      const diff = prevSeen ? gameAnimCountDiff(prevSeen.board, board) : null;
      return {
        gameId: gameId,
        fromSq: "",
        toSq: "",
        from: diff ? diff.from : -1,
        to: diff ? diff.to : -1,
        dice: "",
        board: board,
      };
    }
    if (gameId === "backgammon") {
      const points = Array.isArray(view.points) ? view.points.map(Number) : [];
      const diff = prevSeen ? gameAnimCountDiff(prevSeen.points, points) : null;
      const dice = Array.isArray(view.dice) ? view.dice.join(",") : "";
      return {
        gameId: gameId,
        fromSq: "",
        toSq: "",
        from: diff ? diff.from : -1,
        to: diff ? diff.to : -1,
        dice: dice,
        points: points,
      };
    }
    return { gameId: gameId, fromSq: "", toSq: "", from: -1, to: -1, dice: "" };
  }

  // Снимок раскладки для сравнения со следующей перерисовкой.
  function gameAnimSeenOf(id, events, view) {
    return {
      id: id,
      events: events,
      board: Array.isArray(view.board) ? view.board.map(Number) : null,
      points: Array.isArray(view.points) ? view.points.map(Number) : null,
      dice: Array.isArray(view.dice) ? view.dice.join(",") : "",
    };
  }

  function gameAnimPrepare(table, view) {
    state.gameAnimRun = null;
    const board = ui.gamesBoard;
    if (!board || !table || !table.started) {
      state.gameAnimSeen = null;
      state.gameAnimLast = null;
      state.gameAnimMove = null;
      return;
    }
    const id = String(table.id || "");
    const prevSeen = state.gameAnimSeen && state.gameAnimSeen.id === id ? state.gameAnimSeen : null;
    const events = Number(view.events) || 0;
    const animate = Boolean(prevSeen) && prevSeen.events !== events;
    if (!animate) {
      // Перерисовка без нового события (опрос стола, выбор фишки): двигаться
      // нечему, но подсветку последнего хода надо сохранить.
      const kept =
        state.gameAnimLast &&
        state.gameAnimLast.id === id &&
        state.gameAnimLast.events === events &&
        !table.finished
          ? state.gameAnimLast.move
          : null;
      state.gameAnimMove = kept
        ? {
            active: false,
            gameId: kept.gameId,
            from: kept.from,
            to: kept.to,
            fromSq: kept.fromSq,
            toSq: kept.toSq,
          }
        : null;
      state.gameAnimSeen = gameAnimSeenOf(id, events, view);
      return;
    }
    const move = gameAnimMoveInfo(table, view, prevSeen);
    const reduced = gameAnimReduced();
    state.gameAnimRun = {
      animate: !reduced,
      move: move,
      prevDice: prevSeen ? String(prevSeen.dice || "") : "",
      rects: reduced ? new Map() : gameAnimRects(board),
    };
    state.gameAnimMove = {
      active: !reduced,
      gameId: move.gameId,
      from: move.from,
      to: move.to,
      fromSq: move.fromSq,
      toSq: move.toSq,
    };
    state.gameAnimLast = { id: id, events: events, move: move };
    state.gameAnimSeen = gameAnimSeenOf(id, events, view);
  }

  function gameAnimFinish(table, view) {
    const run = state.gameAnimRun;
    state.gameAnimRun = null;
    const board = ui.gamesBoard;
    if (!run || !run.animate || !board) {
      return;
    }
    const move = run.move || {};
    const slideKeys = {};
    const slideKeyed = (fromKey, toKey, ms) => {
      const fromRect = run.rects.get(fromKey);
      const toEl = board.querySelector('[data-anim-key="' + toKey + '"]');
      if (!fromRect || !toEl) {
        return;
      }
      const toRect = toEl.getBoundingClientRect();
      gameAnimSlide(
        toEl,
        fromRect.x - (toRect.left + toRect.width / 2),
        fromRect.y - (toRect.top + toRect.height / 2),
        ms
      );
      slideKeys[toKey] = true;
    };
    if (move.gameId === "chess" && move.fromSq && move.toSq) {
      slideKeyed("ch:" + move.fromSq, "ch:" + move.toSq, 240);
    }
    if (move.gameId === "checkers" && move.from >= 0 && move.to >= 0) {
      slideKeyed("ck:" + move.from, "ck:" + move.to, 220);
    }
    if (move.gameId === "backgammon" && move.from >= 0 && move.to >= 0) {
      const fromRect = run.rects.get("bg:" + move.from);
      const toEl = board.querySelector('[data-anim-key="bg:' + move.to + '"]');
      if (fromRect && toEl) {
        const point = toEl.closest ? toEl.closest(".bg-point") : null;
        const dark = Boolean(point && point.classList.contains("is-black"));
        const rect = toEl.getBoundingClientRect();
        gameAnimGhost(fromRect, { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }, dark);
        slideKeys["bg:" + move.to] = true;
      }
    }
    if (move.gameId === "backgammon" && move.dice && move.dice !== run.prevDice) {
      board.querySelectorAll(".bg-die").forEach((el) => {
        if (typeof el.animate !== "function") {
          return;
        }
        el.animate(
          [
            { transform: "translateY(-4px) rotate(-14deg) scale(1.18)" },
            { transform: "translateY(0px) rotate(0deg) scale(1)" },
          ],
          { duration: 300, easing: "cubic-bezier(0.22, 0.9, 0.3, 1.2)" }
        );
      });
    }
    board.querySelectorAll("[data-anim-key]").forEach((el) => {
      const key = el.getAttribute("data-anim-key");
      if (!key || run.rects.has(key) || slideKeys[key] || el.classList.contains("game-pop")) {
        return;
      }
      el.classList.add("game-pop");
    });
  }

  function renderGameTable() {
    const table = state.gameTable;
    if (ui.gamesMinBtn) {
      // Мост pywebview появляется после загрузки страницы, поэтому подпись
      // кнопки обновляем здесь же: при первом отрисованном столе он уже есть.
      gamesMinButtonLabel();
    }
    if (state.gameMiniWindow && document.body) {
      // Окно партии показывает либо один стол, либо игровой зал целиком:
      // класс переключает вёрстку (доска на всё окно или лобби).
      document.body.classList.toggle("is-mini-table", Boolean(table));
    }
    if (ui.gamesPlaceholder) {
      ui.gamesPlaceholder.hidden = Boolean(table);
    }
    if (ui.gamesTableView) {
      ui.gamesTableView.hidden = !table;
    }
    // Открытый стол на телефоне сворачивает выбор игры: полю нужен весь экран.
    if (ui.gamesWindow) {
      ui.gamesWindow.classList.toggle("has-table", Boolean(table));
    }
    if (!table) {
      if (state.gameMiniWindow) {
        // В окне партии без стола показывается игровой зал: опрос стола не
        // нужен, а список столов обновляется, пока окно открыто. Номер стола
        // здесь не сбрасываем: стол мог ещё не загрузиться (окно открыли со
        // столом), его сбрасывают явные шаги — «К списку» и закрытие стола.
        gameMiniPollStop();
        gameMiniLobbyPollStart();
      }
      // Стол закрыли или он стал недоступен: если зал был свёрнут в мини-окно,
      // возвращаем его на экран — иначе не осталось бы ни зала, ни мини-окна.
      if (state.gamesMinimized) {
        expandGames();
      }
      if (ui.gamesArena) {
        ui.gamesArena.classList.remove("is-cardgame");
      }
      ["gamesSeats", "gamesBoard", "gamesActions", "gamesLog", "gamesTableButtons"].forEach((key) => {
        setHtml(ui[key], "");
      });
      setText(ui.gamesStatus, "");
      state.gameAnimSeen = null;
      state.gameAnimLast = null;
      state.gameAnimRun = null;
      state.gameAnimMove = null;
      gameMiniRender();
      gameMiniBarRender();
      gameMiniFitTable();
      return;
    }
    const view = gameStateOf(table);
    if (ui.gamesArena) {
      ui.gamesArena.classList.toggle(
        "is-cardgame",
        GAME_CARD_GAMES.indexOf(String(table.gameId || "")) >= 0
      );
    }
    if (
      table.gameId === "durak" &&
      state.gameTransfer &&
      !durakTransferInfo(view).allowed
    ) {
      state.gameTransfer = false;
    }
    setText(ui.gamesTableTitle, table.title + " · " + table.id);
    const started = table.started ? "партия идёт" : "набор игроков";
    const seat = table.yourSeat == null ? "вы наблюдаете" : "вы за местом " + (Number(table.yourSeat) + 1);
    setText(ui.gamesTableSub, gameTitle(table.gameId) + " · " + started + " · " + seat);
    renderGameTableButtons(table);
    renderGameSeats(table);
    renderGameStatus(table, view);
    gameAnimPrepare(table, view);
    setHtml(ui.gamesBoard, gameBoardHtml(table, view));
    gameAnimFinish(table, view);
    setHtml(ui.gamesActions, gameActionsHtml(table, view));
    const log = Array.isArray(view.log) ? view.log : [];
    setHtml(
      ui.gamesLog,
      log.length
        ? log
            .slice(-60)
            .map((line) => "<p>" + gamesEsc(line) + "</p>")
            .join("")
        : '<p class="games-placeholder">Записей пока нет.</p>'
    );
    maybeFlashKozelTrump(table, view);
    maybeCelebrate(table, view);
    maybePlayGameSounds(table, view);
    pokerRaiseRestoreFocus();
    gameMiniRender();
    gameMiniBarRender();
    gameMiniFitTable();
  }

  function maybeFlashKozelTrump(table, view) {
    if (!table || table.gameId !== "kozel" || !table.started) {
      state.gameTrumpPrev = null;
      return;
    }
    const trump = String(view.trump || "");
    const prev = state.gameTrumpPrev;
    state.gameTrumpPrev = trump;
    if (!prev || !trump || prev === trump) {
      return;
    }
    showToast("Козырь сменился: " + (GAME_SUITS[trump] || trump));
    const badge = ui.gamesBoard ? ui.gamesBoard.querySelector(".kozel-trump-badge") : null;
    if (badge) {
      badge.classList.remove("is-flash");
      void badge.offsetWidth;
      badge.classList.add("is-flash");
    }
  }

  function renderGameTableButtons(table) {
    if (!ui.gamesTableButtons) {
      return;
    }
    const host = gameIsHost(table);
    const seat = table.yourSeat;
    const buttons = [];
    buttons.push(
      '<button class="btn ghost tiny" type="button" data-act="rules" title="Правила игры">? Правила</button>'
    );
    if (!table.started) {
      if (seat == null && (table.seats || []).some((item) => !item.taken)) {
        buttons.push('<button class="btn primary tiny" type="button" data-act="join">Сесть за стол</button>');
      }
      if (seat != null) {
        buttons.push('<button class="btn ghost tiny" type="button" data-act="leave">Освободить место</button>');
      }
      if (host) {
        buttons.push('<button class="btn ghost tiny" type="button" data-act="add-bot">+ Бот</button>');
        buttons.push('<button class="btn primary tiny" type="button" data-act="start">Начать</button>');
      }
    } else {
      if (seat != null) {
        buttons.push('<button class="btn ghost tiny" type="button" data-act="leave">Выйти</button>');
      }
      if (host && table.finished) {
        buttons.push('<button class="btn primary tiny" type="button" data-act="restart">Ещё партию</button>');
      }
    }
    if (host) {
      buttons.push('<button class="btn ghost tiny" type="button" data-act="delete">Закрыть стол</button>');
    }
    buttons.push('<button class="btn ghost tiny" type="button" data-act="close-table">К списку</button>');
    if (state.gameMiniWindow) {
      // Окно партии поверх всех окон: «В зал» возвращает к главному окну.
      buttons.push('<button class="btn primary tiny" type="button" data-act="mini-to-main">В зал</button>');
    }
    if (state.gameBusy) {
      buttons.push('<span class="games-busy">…</span>');
    }
    setHtml(ui.gamesTableButtons, buttons.join(""));
  }

  // ---------------------------- Кресла за столом --------------------------- //
  // Пустое кресло, человек и бот выглядят по-разному, поэтому за столом сразу
  // видно, кого можно позвать, а где уже сидит соперник.
  function gameChairIconSvg(kind, level) {
    if (kind === "bot") {
      // Сложность бота видна по цвету: лёгкий — зелёный, средний — голубой,
      // сложный — золотой с короной. Уровень приходит с сервера в месте стола.
      const grade = String(level || "").toLowerCase();
      const tier = grade === "easy" || grade === "hard" ? grade : "medium";
      return (
        '<svg class="chair-icon is-bot-' +
        tier +
        '" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
        (tier === "hard"
          ? '<path d="M7.2 6.4 9.6 3.6l2.4 2 2.4-2 2.4 2.8-1.2 1.6H8.4z" fill="currentColor"/>'
          : "") +
        '<rect x="3.8" y="9.2" width="16.4" height="9.8" rx="3.4" fill="none" stroke="currentColor" stroke-width="1.6"/>' +
        '<rect class="bot-visor" x="7.4" y="12" width="9.2" height="3.6" rx="1.8" fill="currentColor"/>' +
        '<path d="M9.8 17h4.4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/>' +
        '<path d="M12 9.2V5.8" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
        '<circle cx="12" cy="4.4" r="1.5" fill="currentColor"/>' +
        "</svg>"
      );
    }
    return (
      '<svg class="chair-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
      '<path d="M7.2 4.4h9.6c.9 0 1.6.7 1.6 1.6v6.6H5.6V6c0-.9.7-1.6 1.6-1.6Z" fill="none" stroke="currentColor" stroke-width="1.6"/>' +
      '<path d="M4.4 12.6h15.2v3.2c0 .9-.7 1.6-1.6 1.6H6c-.9 0-1.6-.7-1.6-1.6v-3.2Z" fill="none" stroke="currentColor" stroke-width="1.6"/>' +
      '<path d="M7.6 17.4v2.6M16.4 17.4v2.6" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/>' +
      "</svg>"
    );
  }

  function gameChairCardsHtml(count, revealed) {
    const open = Array.isArray(revealed) ? revealed : [];
    const total = Math.max(0, Math.round(Number(count) || 0));
    if (open.length) {
      return (
        '<span class="chair-cards is-open">' +
        open
          .slice(0, 5)
          .map((card) => gamesCardHtml(card))
          .join("") +
        "</span>"
      );
    }
    const shown = Math.min(5, total);
    let backs = "";
    for (let index = 0; index < shown; index += 1) {
      backs += '<span class="chair-card-back" style="--i:' + index + '"></span>';
    }
    return (
      '<span class="chair-cards' +
      (shown ? "" : " is-empty") +
      '">' +
      (shown ? backs : '<span class="chair-card-back"></span>') +
      "</span>"
    );
  }

  function gameChairStatus(table, view, info) {
    const index = Number(info.seat);
    const gameId = String(table.gameId || "");
    const started = Boolean(table.started);
    if (!info.taken) {
      return "свободное место";
    }
    if (!started) {
      return info.bot ? "бот ждёт старта" : "готов к партии";
    }
    if (table.finished) {
      return "партия окончена";
    }
    if (gameId === "poker") {
      if (view.folded && view.folded[index]) {
        return "пас";
      }
      if (view.allin && view.allin[index]) {
        return "all-in";
      }
      if (view.out && view.out[index]) {
        return "выбыл";
      }
    } else {
      const out = Array.isArray(view.out) ? view.out : [];
      if (out.indexOf(index) >= 0) {
        return "вышел";
      }
    }
    return Number(view.turn) === index ? "ходит" : "в игре";
  }

  function gameChairCountLabel(count) {
    const value = Math.max(0, Math.round(Number(count) || 0));
    if (!value) {
      return "без карт";
    }
    const mod10 = value % 10;
    const mod100 = value % 100;
    if (mod10 === 1 && mod100 !== 11) {
      return value + " карта";
    }
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) {
      return value + " карты";
    }
    return value + " карт";
  }


  function gameChairHtml(table, view, info) {
    const index = Number(info.seat);
    const gameId = String(table.gameId || "");
    const started = Boolean(table.started);
    const own = table.yourSeat != null && Number(table.yourSeat) === index;
    const host = gameIsHost(table);
    const taken = Boolean(info.taken);
    const bot = Boolean(info.bot);
    const open = !started;
    const counts = Array.isArray(view.counts) ? view.counts : [];
    const folded = Boolean(view.folded && view.folded[index]);
    const allin = Boolean(view.allin && view.allin[index]);
    let isOut = false;
    if (taken && started) {
      if (gameId === "poker") {
        isOut = Boolean(view.out && view.out[index]);
      } else {
        isOut =
          (Array.isArray(view.out) && view.out.indexOf(index) >= 0) ||
          (gameId === "kozel" && !Number(counts[index] || 0));
      }
    }
    const isTurn = started && !table.finished && Number(view.turn) === index;
    let cardCount = 0;
    let revealed = [];
    let stack = 0;
    let bet = 0;
    if (started && taken) {
      if (gameId === "poker") {
        if (own) {
          cardCount = Array.isArray(view.hand) ? view.hand.length : 0;
        } else {
          const rival =
            (Array.isArray(view.rivals) ? view.rivals : []).find(
              (item) => Number(item.seat) === index
            ) || {};
          cardCount = Number(rival.count || 0);
          revealed = Array.isArray(rival.revealed) ? rival.revealed : [];
        }
        stack = Number((view.stacks || [])[index] || 0);
        bet = Number((view.bets || [])[index] || 0);
      } else {
        cardCount = Number(counts[index] || 0);
      }
    }

    const classes = ["seat-chair"];
    classes.push(!taken ? "is-empty" : bot ? "is-bot" : "is-human");
    if (own) {
      classes.push("is-you");
    }
    if (isTurn) {
      classes.push("is-turn");
    }
    if (isOut) {
      classes.push("is-out");
    }
    if (folded) {
      classes.push("is-folded");
    }
    if (allin) {
      classes.push("is-allin");
    }
    // Старые классы остаются: на них завязаны проверки интерфейса и стили игр.
    if (gameId === "kozel") {
      classes.push("kozel-seat");
    }
    if (gameId === "poker") {
      classes.push("poker-seat");
    }

    const badges = [];
    if (own) {
      badges.push('<span class="chair-badge is-you">Вы</span>');
    }
    if (host && index === 0) {
      badges.push('<span class="chair-badge is-host">хозяин</span>');
    }
    if (bot) {
      badges.push('<span class="chair-badge is-bot">бот</span>');
    }
    if (gameId === "poker" && started) {
      if (Number(view.dealer) === index) {
        badges.push('<span class="poker-badge is-dealer">D</span>');
      }
      if (Number(view.sb) === index) {
        badges.push('<span class="poker-badge">SB</span>');
      }
      if (Number(view.bb) === index) {
        badges.push('<span class="poker-badge">BB</span>');
      }
    }
    if (folded) {
      badges.push('<span class="poker-badge is-fold">пас</span>');
    }
    if (allin) {
      badges.push('<span class="poker-badge is-allin">all-in</span>');
    }
    if (isOut) {
      badges.push('<span class="poker-badge is-out">выбыл</span>');
    }

    let avatar;
    if (!taken) {
      avatar = '<span class="chair-avatar is-empty">' + gameChairIconSvg("chair") + "</span>";
    } else if (bot) {
      avatar =
        '<span class="chair-avatar is-bot">' +
        gameChairIconSvg("bot", info.level) +
        "</span>";
    } else {
      const initial = String(info.name || "?").trim().slice(0, 1).toUpperCase() || "?";
      avatar =
        '<span class="chair-avatar is-human" style="--hue:' +
        ((index * 67 + 168) % 360) +
        '">' +
        gamesEsc(initial) +
        "</span>";
    }

    const actions = [];
    if (open && !taken) {
      if (table.yourSeat == null) {
        actions.push(
          '<button class="chair-btn is-primary" type="button" data-act="join">Сесть</button>'
        );
      }
      if (host) {
        actions.push('<button class="chair-btn" type="button" data-act="add-bot">+ Бот</button>');
      }
    }
    if (open && bot && host) {
      actions.push(
        '<button class="chair-btn is-remove" type="button" data-act="remove-bot" data-seat="' +
        index +
        '" title="Убрать бота" aria-label="Убрать бота">×</button>'
      );
    }

    const foot = [];
    if (started && taken) {
      foot.push(gameChairCardsHtml(cardCount, revealed));
      foot.push(
        '<span class="chair-count">' + gamesEsc(gameChairCountLabel(cardCount)) + "</span>"
      );
      if (gameId === "poker") {
        foot.push('<span class="chair-stack">' + gamesEsc(stack) + " фишек</span>");
      }
      if (gameId === "kozel") {
        const eyes = Array.isArray(view.eyes) ? Number(view.eyes[index] || 0) : null;
        if (eyes != null) {
          foot.push(
            '<span class="chair-count">глазки ' +
              gamesEsc(eyes) +
              "/" +
              gamesEsc(Number(view.target) || 12) +
              "</span>"
          );
        }
      }
    } else if (taken) {
      foot.push('<span class="chair-count">' + (bot ? "готов играть" : "ждём старта") + "</span>");
    } else {
      foot.push('<span class="chair-count">место за столом</span>');
    }

    const levelText = bot && info.levelLabel ? String(info.levelLabel) : "";
    const level =
      levelText && String(info.name || "").indexOf(levelText) < 0
        ? '<span class="chair-level">' + gamesEsc(levelText) + "</span>"
        : "";

    return (
      '<div class="' +
      classes.join(" ") +
      '" data-seat="' +
      index +
      '">' +
      '<span class="chair-no">' +
      (index + 1) +
      "</span>" +
      '<div class="chair-main">' +
      avatar +
      '<span class="chair-info">' +
      '<span class="chair-name">' +
      (taken ? gamesEsc(info.name) : "Свободно") +
      "</span>" +
      '<span class="chair-meta">' +
      gamesEsc(gameChairStatus(table, view, info)) +
      "</span>" +
      level +
      "</span></div>" +
      (bet
        ? '<span class="chair-bet">ставка <b>' + gamesEsc(bet) + "</b></span>"
        : "") +
      '<div class="chair-foot">' +
      foot.join("") +
      "</div>" +
      (badges.length ? '<div class="chair-badges">' + badges.join("") + "</div>" : "") +
      (actions.length ? '<div class="chair-actions">' + actions.join("") + "</div>" : "") +
      "</div>"
    );
  }


  function renderGameSeats(table) {
    if (!ui.gamesSeats) {
      return;
    }
    const seats = Array.isArray(table.seats) ? table.seats : [];
    const cardGame = GAME_CARD_GAMES.indexOf(String(table.gameId || "")) >= 0;
    if (!cardGame) {
      // Прочие игры: прежний компактный список мест, но с иконкой места —
      // кресло, человечек или бот (цвет и корона показывают сложность бота).
      setHtml(
        ui.gamesSeats,
        seats
          .map((item) => {
            const tags = [];
            if (item.you) {
              tags.push('<span class="seat-tag is-you">вы</span>');
            }
            if (item.bot) {
              tags.push('<span class="seat-tag is-bot">бот</span>');
            }
            if (Number(item.seat) === 0) {
              tags.push('<span class="seat-tag">хозяин</span>');
            }
            let icon;
            if (!item.taken) {
              icon = '<span class="game-seat-icon is-empty">' + gameChairIconSvg("chair") + "</span>";
            } else if (item.bot) {
              icon =
                '<span class="game-seat-icon is-bot">' +
                gameChairIconSvg("bot", item.level) +
                "</span>";
            } else {
              const initial = String(item.name || "?").trim().slice(0, 1).toUpperCase() || "?";
              icon =
                '<span class="game-seat-icon is-human" style="--hue:' +
                ((Number(item.seat) * 67 + 168) % 360) +
                '">' +
                gamesEsc(initial) +
                "</span>";
            }
            return (
              '<div class="game-seat ' +
              (item.taken ? "is-taken" : "is-free") +
              '"><span class="seat-index">' +
              (Number(item.seat) + 1) +
              "</span>" +
              icon +
              '<span class="seat-name">' +
              gamesEsc(item.name) +
              "</span>" +
              tags.join("") +
              "</div>"
            );
          })
          .join("")
      );
      return;
    }
    const view = gameStateOf(table);
    const own = table.yourSeat == null ? null : Number(table.yourSeat);
    const total = seats.length;
    // Соперники идут по часовой стрелке от своего места: так верхний ряд
    // показывает следующих игроков, а не случайный порядок номеров.
    const others = seats
      .filter((item) => own == null || Number(item.seat) !== own)
      .slice()
      .sort((left, right) => {
        if (own == null) {
          return Number(left.seat) - Number(right.seat);
        }
        const rankLeft = (Number(left.seat) - own - 1 + total * 2) % total;
        const rankRight = (Number(right.seat) - own - 1 + total * 2) % total;
        return rankLeft - rankRight;
      });
    const count = others.length;
    let topCount = count;
    let sideCount = 0;
    if (count >= 7) {
      topCount = count - 4;
      sideCount = 2;
    } else if (count === 6) {
      topCount = 4;
      sideCount = 1;
    } else if (count >= 4) {
      topCount = count - 2;
      sideCount = 1;
    }
    const top = others.slice(0, topCount);
    const leftSeats = others.slice(topCount, topCount + Math.ceil(sideCount / 2));
    const rightSeats = others.slice(topCount + Math.ceil(sideCount / 2));
    const ownSeat = own == null ? null : seats.find((item) => Number(item.seat) === own) || null;
    const chair = (item) => gameChairHtml(table, view, item || { seat: 0, taken: false, bot: false });
    setHtml(
      ui.gamesSeats,
      '<div class="seat-ring is-top">' + top.map(chair).join("") + "</div>" +
      '<div class="seat-ring is-left">' + leftSeats.map(chair).join("") + "</div>" +
      '<div class="seat-ring is-right">' + rightSeats.map(chair).join("") + "</div>" +
      '<div class="seat-ring is-bottom">' + (ownSeat ? chair(ownSeat) : "") + "</div>"
    );
  }

  function renderGameStatus(table, view) {
    if (!ui.gamesStatus) {
      return;
    }
    const parts = [];
    if (table.error) {
      parts.push("Ошибка: " + table.error);
    }
    if (table.finished && table.result) {
      parts.push("Итог: " + table.result);
    }
    if (table.started && !table.finished) {
      if (table.gameId === "poker") {
        parts.push("банк " + gamesEsc(view.pot || 0) + " · " + gamesEsc(view.streetLabel || view.street || ""));
      }
      if (table.gameId === "battleship" && view.phase === "place") {
        const ready = Array.isArray(view.ready) ? view.ready : [];
        parts.push("Расстановка флота: " + ready.filter(Boolean).length + "/" + ready.length);
      } else if (table.gameId === "kozel") {
        const eyes = Array.isArray(view.eyes) ? view.eyes : [];
        parts.push(
          "козырь " +
            kozelSuitLabel(view.trump) +
            (view.trumpCard ? " (" + view.trumpCard + ")" : "") +
            " · раунд " +
            (view.round || 1) +
            " · в колоде " +
            (view.deckLeft || 0) +
            " · глазки " +
            eyes.join("/") +
            " до " +
            (view.target || 12)
        );
        if (view.turn != null) {
          parts.push("ход: " + gameSeatName(table, view.turn));
        }
      } else if (view.turn != null) {
        parts.push("Ход: " + gameSeatName(table, view.turn));
      }
      if (table.yourSeat != null && view.turn === table.yourSeat) {
        parts.push("ваш ход");
      }
      if (table.gameId === "backgammon" && Array.isArray(view.dice) && view.dice.length) {
        parts.push("кубики: " + view.dice.join(" + "));
      }
    }
    if (!parts.length) {
      const free = (table.seats || []).filter((item) => !item.taken).length;
      parts.push(free ? "Свободных мест: " + free : "Все места заняты");
    }
    setText(ui.gamesStatus, parts.join(" · "));
  }

  function gamesCardParts(card) {
    const text = String(card || "").toUpperCase();
    // Джокеры «Козла»: цвет задан самой картой, масти у них нет.
    if (text === "RJ") {
      return { raw: text, rank: "Дж", suit: "♥♦", red: true, joker: true };
    }
    if (text === "BJ") {
      return { raw: text, rank: "Дж", suit: "♠♣", red: false, joker: true };
    }
    return {
      raw: text,
      rank: text.slice(0, -1),
      suit: GAME_SUITS[text.slice(-1)] || text.slice(-1),
      red: text.slice(-1) === "H" || text.slice(-1) === "D",
      joker: false,
    };
  }

  function gamesCardHtml(card, attrs) {
    const info = gamesCardParts(card);
    return (
      '<span class="gcard' +
      (info.red ? " is-red" : "") +
      (info.joker ? " is-joker" : "") +
      '"' +
      (attrs ? " " + attrs : "") +
      '><span class="gcard-rank">' +
      gamesEsc(info.rank) +
      '</span><span class="gcard-suit">' +
      gamesEsc(info.suit) +
      "</span></span>"
    );
  }

  function gamesCardButton(card, attr, extraClass, disabled) {
    return (
      '<button type="button" class="gcard-btn' +
      (extraClass ? " " + extraClass : "") +
      '" ' +
      attr +
      (disabled ? " disabled" : "") +
      ">" +
      gamesCardHtml(card) +
      "</button>"
    );
  }

  function gamesMyTurn(table, view) {
    return table.yourSeat != null && view.turn === table.yourSeat && !table.finished;
  }

  function gameBoardHtml(table, view) {
    if (!table.started) {
      return '<p class="games-placeholder">Сядьте за стол и начните партию.</p>';
    }
    switch (table.gameId) {
      case "tictactoe":
        return ticTacToeHtml(table, view);
      case "chess":
        return chessBoardHtml(table, view);
      case "checkers":
        return checkersBoardHtml(table, view);
      case "backgammon":
        return backgammonBoardHtml(table, view);
      case "battleship":
        return battleshipBoardHtml(table, view);
      case "durak":
        return durakBoardHtml(table, view);
      case "cvetosbros":
        return cvetBoardHtml(table, view);
      case "kozel":
        return kozelBoardHtml(table, view);
      case "poker":
        return pokerBoardHtml(table, view);
      default:
        return '<p class="games-placeholder">Для этой игры нет отрисовки.</p>';
    }
  }

  function ticTacToeHtml(table, view) {
    const cells = Array.isArray(view.cells) ? view.cells : [];
    const line = Array.isArray(view.line) ? view.line.map(Number) : [];
    const mine = gamesMyTurn(table, view);
    const parts = [];
    cells.forEach((value, index) => {
      const cell = Number(value) || 0;
      const win = line.indexOf(index) >= 0;
      const label = cell === 1 ? "×" : cell === 2 ? "○" : "";
      const disabled = !mine || cell !== 0;
      parts.push(
        '<button type="button" class="ttt-cell' +
          (win ? " is-win" : "") +
          (cell ? " is-set" : "") +
          (cell === 1 ? " is-x" : cell === 2 ? " is-o" : "") +
          '" data-gcell="' +
          index +
          '"' +
          (cell ? ' data-anim-key="ttt:' + index + '"' : "") +
          (disabled ? " disabled" : "") +
          ">" +
          label +
          "</button>"
      );
    });
    const score = view.score || {};
    const wins = Array.isArray(score.wins) ? score.wins : [0, 0];
    return (
      '<div class="ttt-board ttt-size-' +
      (Number(view.size) || 3) +
      '">' +
      parts.join("") +
      "</div>" +
      '<p class="games-hint">Вы играете ' +
      (Number(view.mark) === 2 ? "ноликами" : "крестиками") +
      " · счёт по победам " +
      gamesEsc(wins[0]) +
      ":" +
      gamesEsc(wins[1]) +
      ", ничьи " +
      gamesEsc(score.draws || 0) +
      "</p>"
    );
  }

  function checkersBoardHtml(table, view) {
    const board = Array.isArray(view.board) ? view.board : [];
    const flip = Boolean(view.flip);
    const moves = view.moves || {};
    const mine = gamesMyTurn(table, view);
    const selected = typeof state.gameSelection === "number" ? state.gameSelection : null;
    const targets = new Set();
    if (selected != null && Array.isArray(moves[String(selected)])) {
      moves[String(selected)].forEach((move) => targets.add(Number(move.to)));
    }
    const lastMove =
      state.gameAnimMove && state.gameAnimMove.gameId === "checkers" ? state.gameAnimMove : null;
    const rows = [];
    for (let row = 0; row < 8; row += 1) {
      const real_row = flip ? 7 - row : row;
      const cells = [];
      for (let col = 0; col < 8; col += 1) {
        const real_col = flip ? 7 - col : col;
        const index = real_row * 8 + real_col;
        const value = Number(board[index]) || 0;
        const dark = (real_row + real_col) % 2 === 1;
        const classes = ["checkers-cell", dark ? "is-dark" : "is-light"];
        if (value) {
          classes.push(value > 0 ? "is-white" : "is-black");
          classes.push(Math.abs(value) > 1 ? "is-king" : "is-man");
        }
        if (selected === index) {
          classes.push("is-selected");
        }
        if (targets.has(index)) {
          classes.push("is-target");
        }
        if (lastMove && lastMove.from === index) {
          classes.push("is-last-from");
        }
        if (lastMove && lastMove.to === index) {
          classes.push("is-last-to");
        }
        const canPick = mine && value !== 0 && Array.isArray(moves[String(index)]);
        const label = value
          ? '<span class="checkers-piece" data-anim-key="ck:' +
            index +
            '">' +
            (Math.abs(value) > 1 ? "♛" : "●") +
            "</span>"
          : "";
        cells.push(
          '<button type="button" class="' +
            classes.join(" ") +
            '" ' +
            (canPick ? 'data-gpick="' + index + '"' : targets.has(index) ? 'data-gto="' + index + '"' : "") +
            ">" +
            label +
            "</button>"
        );
      }
      rows.push('<div class="checkers-row">' + cells.join("") + "</div>");
    }
    const counts = Array.isArray(view.counts) ? view.counts : [];
    return (
      '<div class="checkers-board">' +
      rows.join("") +
      "</div>" +
      '<p class="games-hint">Белые: ' +
      gamesEsc((counts[0] && counts[0].men) || 0) +
      " простых, " +
      gamesEsc((counts[0] && counts[0].kings) || 0) +
      " дамок · чёрные: " +
      gamesEsc((counts[1] && counts[1].men) || 0) +
      " простых, " +
      gamesEsc((counts[1] && counts[1].kings) || 0) +
      " дамок" +
      (view.mustCapture ? " · взятие обязательно" : "") +
      "</p>"
    );
  }

  function chessBoardHtml(table, view) {
    const layout = String(view.fen || "").split(" ")[0];
    const rows = layout ? layout.split("/") : [];
    const flip = view.yourColor === "b";
    const legal = view.legal || {};
    const mine = gamesMyTurn(table, view);
    const own = view.yourColor === "b" ? "b" : "w";
    const selected = typeof state.gameSelection === "string" ? state.gameSelection : null;
    const targets = new Set(selected && Array.isArray(legal[selected]) ? legal[selected] : []);
    const last = view.last || {};
    const check = view.checkSquare || "";
    const html = [];
    for (let row = 0; row < 8; row += 1) {
      const rankIndex = flip ? 7 - row : row;
      const rank = 8 - rankIndex;
      const expanded = [];
      String(rows[rankIndex] || "8")
        .split("")
        .forEach((char) => {
          if (/\d/.test(char)) {
            for (let step = 0; step < Number(char); step += 1) {
              expanded.push("");
            }
          } else {
            expanded.push(char);
          }
        });
      html.push('<div class="chess-row">');
      for (let col = 0; col < 8; col += 1) {
        const fileIndex = flip ? 7 - col : col;
        const file = CHESS_FILES[fileIndex];
        const square = file + rank;
        const piece = expanded[fileIndex] || "";
        const light = (rankIndex + fileIndex) % 2 === 0;
        const classes = ["chess-cell", light ? "is-light" : "is-dark"];
        if (piece) {
          classes.push(piece === piece.toUpperCase() ? "is-white" : "is-black");
        }
        if (last && (last.from === square || last.to === square)) {
          classes.push("is-last");
          if (last.from === square) {
            classes.push("is-last-from");
          }
          if (last.to === square) {
            classes.push("is-last-to");
          }
        }
        if (check === square) {
          classes.push("is-check");
        }
        if (selected === square) {
          classes.push("is-selected");
        }
        if (targets.has(square)) {
          classes.push("is-target");
        }
        const ownPiece = piece && (own === "w" ? piece === piece.toUpperCase() : piece === piece.toLowerCase());
        const clickable = mine && ((ownPiece && Array.isArray(legal[square])) || targets.has(square));
        let attrs = "";
        if (clickable) {
          attrs = ' data-gsq="' + gamesEsc(square) + '"';
        }
        let inner = "";
        if (piece) {
          inner +=
            '<span class="chess-piece" data-anim-key="ch:' +
            gamesEsc(square) +
            '">' +
            (CHESS_PIECES[piece] || piece) +
            "</span>";
        }
        if (targets.has(square)) {
          inner += '<span class="chess-dot"></span>';
        }
        html.push(
          '<button type="button" class="' +
            classes.join(" ") +
            '"' +
            attrs +
            '><span class="chess-label">' +
            (col === 0 ? rank : "") +
            "</span>" +
            inner +
            '<span class="chess-label is-file">' +
            (row === 7 ? file : "") +
            "</span></button>"
        );
      }
      html.push("</div>");
    }
    const captured = view.captured || {};
    const lost = (list) =>
      (Array.isArray(list) ? list : []).map((item) => CHESS_PIECES[item] || item).join("");
    return (
      '<div class="chess-board">' +
      html.join("") +
      "</div>" +
      '<p class="games-hint">Вы играете ' +
      (own === "w" ? "белыми" : "чёрными") +
      " · ход №" +
      gamesEsc(view.moveNumber || 1) +
      (view.check ? " · шах!" : "") +
      " · взято у вас: " +
      gamesEsc(lost(captured[own]) || "—") +
      "</p>"
    );
  }

  function backgammonBoardHtml(table, view) {
    const points = Array.isArray(view.points) ? view.points : [];
    const flip = Boolean(view.flip);
    const moves = Array.isArray(view.moves) ? view.moves : [];
    const mine = gamesMyTurn(table, view);
    const selected = typeof state.gameSelection === "number" ? state.gameSelection : null;
    const lastMove =
      state.gameAnimMove && state.gameAnimMove.gameId === "backgammon" ? state.gameAnimMove : null;
    const sources = new Set(moves.map((move) => Number(move.from)));
    const barOnly = mine && moves.length > 0 && moves.every((move) => Number(move.from) === -1);
    const pickFrom = barOnly ? -1 : selected;
    const targets = new Set(
      moves.filter((move) => Number(move.from) === pickFrom).map((move) => Number(move.to))
    );
    const off = Array.isArray(view.off) ? view.off : [0, 0];
    const bar = Array.isArray(view.bar) ? view.bar : [0, 0];
    const home = Array.isArray(view.home) ? view.home.map(Number) : [];
    const rolled = Array.isArray(view.rolled) ? view.rolled.map(Number) : [];
    const used = Array.isArray(view.usedDice) ? view.usedDice.map(Number) : [];
    const headUsed = Number(view.headUsed) || 0;
    const headLimit = Number(view.headLimit) || 1;
    const bottom = [];
    const top = [];
    for (let step = 0; step < 12; step += 1) {
      if (flip) {
        bottom.push(12 + step);
        top.push(11 - step);
      } else {
        bottom.push(11 - step);
        top.push(12 + step);
      }
    }
    const pointHtml = (index, isTop) => {
      const value = Number(points[index]) || 0;
      const count = Math.abs(value);
      const owner = value > 0 ? "is-white" : value < 0 ? "is-black" : "";
      const classes = ["bg-point", owner || "is-empty", isTop ? "is-top" : "is-bottom"];
      if (selected === index) {
        classes.push("is-selected");
      }
      if (targets.has(index)) {
        classes.push("is-target");
      }
      if (home.indexOf(index) >= 0) {
        classes.push("is-home");
      }
      if (lastMove && lastMove.from === index) {
        classes.push("is-last-from");
      }
      if (lastMove && lastMove.to === index) {
        classes.push("is-last-to");
      }
      const canPick = mine && sources.has(index);
      const attr = canPick
        ? ' data-gbg="' + index + '"'
        : targets.has(index)
        ? ' data-gbgt="' + index + '"'
        : "";
      const stack = [];
      for (let step = 0; step < Math.min(count, 5); step += 1) {
        stack.push(
          '<span class="bg-checker"' +
            (step === 0 ? ' data-anim-key="bg:' + index + '"' : "") +
            "></span>"
        );
      }
      return (
        '<button type="button" class="' +
        classes.join(" ") +
        '"' +
        attr +
        ">" +
        '<span class="bg-count">' +
        (count > 1 ? count : "") +
        "</span>" +
        '<span class="bg-stack">' +
        stack.join("") +
        "</span>" +
        '<span class="bg-index">' +
        (index + 1) +
        "</span></button>"
      );
    };
    const halfHtml = (list, isTop) =>
      '<div class="bg-half ' +
      (isTop ? "is-top" : "is-bottom") +
      '">' +
      list.map((index) => pointHtml(index, isTop)).join("") +
      "</div>";
    const sideHtml = (left) => {
      const bottomHalf = left ? bottom.slice(0, 6) : bottom.slice(6);
      const topHalf = left ? top.slice(0, 6) : top.slice(6);
      return '<div class="bg-side">' + halfHtml(topHalf, true) + halfHtml(bottomHalf, false) + "</div>";
    };
    const barMine = Number(view.barMine) || 0;
    const barTheirs = Number(view.barTheirs) || 0;
    const barPickable = mine && sources.has(-1);
    const barClasses = ["bg-bar-col"];
    if (selected === -1) {
      barClasses.push("is-selected");
    }
    if (barPickable) {
      barClasses.push("is-pickable");
    }
    const barHtml =
      '<div class="' +
      barClasses.join(" ") +
      '"' +
      (barPickable ? ' data-gbg="-1"' : "") +
      ">" +
      '<span class="bg-bar-side">' +
      barTheirs +
      "</span>" +
      '<span class="bg-bar-label">бар</span>' +
      '<span class="bg-bar-side is-mine">' +
      barMine +
      "</span>" +
      "</div>";
    const usedLeft = used.slice();
    const diceHtml = rolled.length
      ? rolled
          .map((value) => {
            const at = usedLeft.indexOf(value);
            const isUsed = at >= 0;
            if (isUsed) {
              usedLeft.splice(at, 1);
            }
            return '<span class="bg-die' + (isUsed ? " is-used" : "") + '">' + value + "</span>";
          })
          .join("")
      : '<span class="bg-die is-empty">—</span>';
    const headHtml =
      view.variant === "long"
        ? '<span class="bg-chip">голова: ' + headUsed + "/" + headLimit + "</span>"
        : "";
    const traysHtml =
      '<div class="bg-trays">' +
      '<div class="bg-tray"><span class="bg-tray-label">вынесли: ' +
      (Number(off[0]) || 0) +
      "/" +
      (Number(view.target) || 15) +
      "</span></div>" +
      '<div class="bg-dice">' +
      diceHtml +
      headHtml +
      "</div>" +
      '<div class="bg-tray is-right"><span class="bg-tray-label">соперник: ' +
      (Number(off[1]) || 0) +
      "/" +
      (Number(view.target) || 15) +
      "</span></div>" +
      "</div>";
    const variantText = view.variant === "long" ? "длинные" : "короткие";
    const hint = view.hint || (mine ? "Выберите шашку, затем подсвеченный пункт." : "Ждём соперника.");
    return (
      '<div class="bg-wrap">' +
      '<div class="bg-court">' +
      sideHtml(true) +
      barHtml +
      sideHtml(false) +
      "</div>" +
      traysHtml +
      "</div>" +
      '<p class="games-hint">Нарды ' +
      gamesEsc(variantText) +
      " · " +
      gamesEsc(hint) +
      " · бар " +
      gamesEsc(bar[0]) +
      ":" +
      gamesEsc(bar[1]) +
      "</p>"
    );
  }

  function battleshipPlacement() {
    if (!state.gamePlacement || !Array.isArray(state.gamePlacement.ships)) {
      state.gamePlacement = { ships: [], horizontal: true };
    }
    return state.gamePlacement;
  }

  function battleshipRemaining(view) {
    const fleet = (Array.isArray(view.fleet) && view.fleet.length ? view.fleet : [4, 3, 3, 2, 2, 2, 1, 1, 1, 1]).slice();
    battleshipPlacement().ships.forEach((ship) => {
      const index = fleet.indexOf(Array.isArray(ship) ? ship.length : 0);
      if (index >= 0) {
        fleet.splice(index, 1);
      }
    });
    return fleet;
  }

  function battleshipNeighbours(cell) {
    const row = Math.floor(cell / 10);
    const col = cell % 10;
    const result = [];
    for (let dr = -1; dr <= 1; dr += 1) {
      for (let dc = -1; dc <= 1; dc += 1) {
        if (!dr && !dc) {
          continue;
        }
        const r = row + dr;
        const c = col + dc;
        if (r >= 0 && r < 10 && c >= 0 && c < 10) {
          result.push(r * 10 + c);
        }
      }
    }
    return result;
  }

  function battleshipCanPlace(cells, placed) {
    const occupied = new Set();
    placed.forEach((ship) => ship.forEach((item) => occupied.add(item)));
    if (cells.some((item) => occupied.has(item))) {
      return false;
    }
    const blocked = new Set();
    occupied.forEach((item) => battleshipNeighbours(item).forEach((near) => blocked.add(near)));
    return !cells.some((item) => blocked.has(item));
  }

  function battleshipPlaceShip(cell) {
    const placement = battleshipPlacement();
    const remaining = battleshipRemaining(gameStateOf(state.gameTable));
    if (!remaining.length) {
      showToast("Все корабли расставлены — нажмите «Готово»");
      return;
    }
    const size = remaining[0];
    const row = Math.floor(cell / 10);
    const col = cell % 10;
    const cells = [];
    for (let step = 0; step < size; step += 1) {
      const r = placement.horizontal ? row : row + step;
      const c = placement.horizontal ? col + step : col;
      if (r > 9 || c > 9) {
        showToast("Корабль не помещается — поверните его");
        return;
      }
      cells.push(r * 10 + c);
    }
    if (!battleshipCanPlace(cells, placement.ships)) {
      showToast("Здесь нельзя: мешают другие корабли");
      return;
    }
    placement.ships.push(cells);
    renderGameTable();
  }

  function battleshipClear() {
    battleshipPlacement().ships = [];
    renderGameTable();
  }

  function battleshipRandom() {
    const placement = battleshipPlacement();
    placement.ships = [];
    const fleet = [4, 3, 3, 2, 2, 2, 1, 1, 1, 1];
    for (let attempt = 0; attempt < 600 && placement.ships.length < fleet.length; attempt += 1) {
      const size = fleet[placement.ships.length];
      const horizontal = Math.random() < 0.5;
      const row = Math.floor(Math.random() * 10);
      const col = Math.floor(Math.random() * 10);
      const cells = [];
      let ok = true;
      for (let step = 0; step < size; step += 1) {
        const r = horizontal ? row : row + step;
        const c = horizontal ? col + step : col;
        if (r > 9 || c > 9) {
          ok = false;
          break;
        }
        cells.push(r * 10 + c);
      }
      if (!ok || !battleshipCanPlace(cells, placement.ships)) {
        continue;
      }
      placement.ships.push(cells);
    }
    renderGameTable();
  }

  function battleshipGridHtml(name, shipCells, marks, attrsFor, keyPrefix) {
    const parts = [];
    for (let cell = 0; cell < 100; cell += 1) {
      const classes = ["bs-cell"];
      if (shipCells.has(cell)) {
        classes.push("is-ship");
      }
      const mark = String(marks[String(cell)] || "");
      if (mark) {
        classes.push("is-" + mark);
      }
      parts.push(
        '<button type="button" class="' +
          classes.join(" ") +
          '" ' +
          (attrsFor ? attrsFor(cell, mark) : "") +
          ">" +
          '<span class="bs-mark"' +
          (mark && keyPrefix ? ' data-anim-key="' + keyPrefix + ":" + cell + '"' : "") +
          ">" +
          (mark === "miss" ? "·" : mark === "hit" ? "✕" : mark === "sunk" ? "▣" : "") +
          "</span></button>"
      );
    }
    return (
      '<div class="bs-grid-wrap"><span class="bs-grid-title">' +
      gamesEsc(name) +
      '</span><div class="bs-grid">' +
      parts.join("") +
      "</div></div>"
    );
  }

  function battleshipBoardHtml(table, view) {
    const mine = new Set();
    (Array.isArray(view.myShips) ? view.myShips : []).forEach((ship) =>
      ship.forEach((cell) => mine.add(Number(cell)))
    );
    if (String(view.phase || "") === "place") {
      const placement = battleshipPlacement();
      const placed = new Set();
      placement.ships.forEach((ship) => ship.forEach((cell) => placed.add(cell)));
      const remaining = battleshipRemaining(view);
      const ready = Boolean(view.ready && view.ready[table.yourSeat]);
      const attrsFor = (cell) => (ready ? "" : 'data-gship="' + cell + '"');
      const fleet = remaining.length ? "осталось: " + remaining.join(", ") : "все корабли на поле";
      return (
        battleshipGridHtml("Ваш флот", placed, {}, attrsFor, "bs-place") +
        '<p class="games-hint">' +
        gamesEsc(fleet) +
        " · направление: " +
        (placement.horizontal ? "горизонтально" : "вертикально") +
        " · соперник " +
        (view.ready && view.ready[1 - table.yourSeat] ? "готов" : "расставляет") +
        "</p>"
      );
    }
    const myTurn = gamesMyTurn(table, view);
    const attrsFor = (cell, mark) => (myTurn && !mark ? 'data-gbs="' + cell + '"' : "");
    return (
      '<div class="bs-boards">' +
      battleshipGridHtml("Ваше поле", mine, view.myShots || {}, null, "bs-my") +
      battleshipGridHtml("Поле соперника", new Set(), view.enemyShots || {}, attrsFor, "bs-en") +
      "</div>" +
      '<p class="games-hint">Живых кораблей у вас: ' +
      gamesEsc(view.alive ? view.alive[table.yourSeat] : "?") +
      " · у соперника: " +
      gamesEsc(view.alive ? view.alive[1 - table.yourSeat] : "?") +
      " · потоплено у него: " +
      gamesEsc((Array.isArray(view.sunkEnemy) ? view.sunkEnemy : []).length) +
      "</p>"
    );
  }

  function durakDeckHtml(view, trump) {
    const deckCount = Math.max(0, Number(view.deck || 0));
    const trumpSuit = GAME_SUITS[trump] || trump || "—";
    const trumpCard = String(view.trumpCard || "");
    const red = trump === "H" || trump === "D";
    const caption = '<span class="durak-pile-caption">Колода ' + gamesEsc(trumpSuit) + "</span>";
    if (!deckCount) {
      return (
        '<div class="durak-pile durak-deck is-empty">' +
        '<span class="durak-deck-ghost' +
        (red ? " is-red" : "") +
        '">' +
        gamesEsc(trumpSuit) +
        "</span>" +
        caption +
        "</div>"
      );
    }
    const closed = Math.max(0, deckCount - 1);
    const layers = closed ? Math.max(1, Math.min(6, Math.ceil(closed / 4))) : 0;
    let backs = "";
    for (let index = 0; index < layers; index += 1) {
      backs +=
        '<span class="durak-deck-back" style="transform: translate(' +
        -index * 2 +
        "px, " +
        -index * 2 +
        'px)"></span>';
    }
    return (
      '<div class="durak-pile durak-deck' +
      (deckCount === 1 ? " is-last" : "") +
      '">' +
      (trumpCard ? '<span class="durak-deck-trump">' + gamesCardHtml(trumpCard) + "</span>" : "") +
      (backs ? '<span class="durak-deck-stack">' + backs + "</span>" : "") +
      '<span class="durak-deck-badge">' +
      gamesEsc(deckCount) +
      "</span>" +
      caption +
      "</div>"
    );
  }

  function durakDiscardHtml(count) {
    const total = Math.max(0, Number(count || 0));
    if (!total) {
      return "";
    }
    const layers = Math.max(1, Math.min(5, Math.ceil(total / 6)));
    let backs = "";
    for (let index = 0; index < layers; index += 1) {
      backs +=
        '<span class="durak-deck-back is-discard" style="transform: translate(' +
        -index * 2 +
        "px, " +
        -index * 2 +
        'px)"></span>';
    }
    return (
      '<div class="durak-pile durak-discard" data-anim-key="durak:discard:' +
      total +
      '">' +
      '<span class="durak-deck-stack">' +
      backs +
      "</span>" +
      '<span class="durak-deck-badge is-dim">' +
      gamesEsc(total) +
      "</span>" +
      '<span class="durak-pile-caption">Отбой</span>' +
      "</div>"
    );
  }

  // Правила перевода считает движок (view.transfer), UI только показывает кнопку,
  // подсветку и причину отказа. view.transferCards оставлен для совместимости.
  function durakTransferInfo(view) {
    const raw = view && typeof view.transfer === "object" && view.transfer ? view.transfer : {};
    const legacy = Array.isArray(view && view.transferCards) ? view.transferCards : [];
    const cards = Array.isArray(raw.cards) ? raw.cards : legacy;
    return {
      mode: String(raw.mode || (view && view.mode) || ""),
      allowed: Boolean(raw.allowed),
      cards: cards,
      target: raw.target == null ? null : Number(raw.target),
      targetName: String(raw.targetName || ""),
      reason: String(raw.reason || ""),
    };
  }

  function durakTransferTargetName(table, transfer) {
    if (transfer.targetName) {
      return transfer.targetName;
    }
    if (transfer.target == null || !Number.isFinite(transfer.target)) {
      return "следующего игрока";
    }
    return gameSeatName(table, transfer.target);
  }

  function durakHintText(table, view) {
    const mine = gamesMyTurn(table, view);
    const transfer = durakTransferInfo(view);
    let text;
    if (!mine) {
      text = "Ждём хода: " + gameSeatName(table, view.turn) + ".";
    } else if (Number(view.turn) === Number(view.attacker)) {
      text =
        Array.isArray(view.table) && view.table.length
          ? "Подкиньте карту того же достоинства или нажмите «Бито»."
          : "Ваш ход: выберите карту для атаки.";
    } else {
      text = "Отбивайтесь: выберите карту или нажмите «Взять».";
      if (transfer.mode === "transfer") {
        if (transfer.allowed) {
          const target = durakTransferTargetName(table, transfer);
          text += state.gameTransfer
            ? " Перевод включён — кликните подсвеченную карту: ход уйдёт на " + target + "."
            : " Можно перевести на " + target + " — нажмите «Перевод».";
        } else if (transfer.reason) {
          text += " Перевод недоступен: " + transfer.reason + ".";
        }
      }
    }
    return text;
  }

  function durakBoardHtml(table, view) {
    const trump = String(view.trump || "");
    const table_ = Array.isArray(view.table) ? view.table : [];
    const pairs = table_.length
      ? table_
          .map(
            (pair) =>
              '<div class="durak-pair" data-anim-key="durak:pair:' +
              gamesEsc(pair.attack) +
              ":" +
              gamesEsc(pair.defend || "-") +
              '">' +
              gamesCardHtml(pair.attack) +
              (pair.defend ? gamesCardHtml(pair.defend) : '<span class="durak-empty">?</span>') +
              "</div>"
          )
          .join("")
      : '<span class="games-placeholder">Стол пуст</span>';
    const hand = Array.isArray(view.hand) ? view.hand : [];
    const mine = gamesMyTurn(table, view);
    const transferInfo = durakTransferInfo(view);
    const transfer = Boolean(state.gameTransfer) && transferInfo.allowed;
    const transferCards = transferInfo.cards;
    const handHtml = hand.length
      ? hand
          .map((card) => {
            const isTransfer = transfer && transferCards.indexOf(card) >= 0;
            return gamesCardButton(
              card,
              'data-gplay="' +
                gamesEsc(card) +
                '" data-anim-key="durak:hand:' +
                gamesEsc(card) +
                '"' +
                (isTransfer ? ' data-gtransfer="1"' : ""),
              isTransfer ? "is-transfer" : "",
              !mine
            );
          })
          .join("")
      : '<span class="games-placeholder">Карт нет</span>';
    const modeLabel = String(view.mode || "") === "transfer" ? "переводной" : "подкидной";
    return (
      '<div class="durak-meta">' +
      '<span class="durak-chip">Атакует: ' +
      gamesEsc(gameSeatName(table, view.attacker)) +
      "</span>" +
      '<span class="durak-chip">Отбивается: ' +
      gamesEsc(gameSeatName(table, view.defender)) +
      "</span>" +
      '<span class="durak-chip">Козырь: ' +
      gamesEsc(GAME_SUITS[trump] || trump || "—") +
      "</span>" +
      '<span class="durak-chip">' +
      gamesEsc(modeLabel) +
      " · в отбое до " +
      gamesEsc(view.maxPairs || 0) +
      "</span>" +
      "</div>" +
      '<div class="durak-field">' +
      '<div class="durak-piles">' +
      durakDeckHtml(view, trump) +
      durakDiscardHtml(view.discard) +
      "</div>" +
      '<div class="durak-table">' +
      pairs +
      "</div>" +
      "</div>" +
      '<div class="durak-hand">' + handHtml + "</div>"
    );
  }

  function cvetColorName(color) {
    return GAME_CVET_COLORS[String(color || "").toUpperCase()] || "любой";
  }

  function cvetCardLabel(card) {
    const value = String((card && card.value) || "");
    return GAME_CVET_VALUES[value] || value;
  }

  function cvetCardSymbol(card) {
    const value = String((card && card.value) || "");
    return GAME_CVET_SYMBOLS[value] || value;
  }

  function cvetCardHtml(card, attrs, extraClass, disabled, animKey) {
    const color = String((card && card.color) || "W").toUpperCase();
    const wild = color === "W";
    const classes = ["cvet-card", "cvet-" + color.toLowerCase()];
    if (extraClass) {
      classes.push(extraClass);
    }
    const tag = attrs ? "button" : "span";
    const symbol = gamesEsc(cvetCardSymbol(card));
    const label = gamesEsc(cvetCardLabel(card));
    return (
      "<" +
      tag +
      (attrs ? ' type="button" ' + attrs + (disabled ? " disabled" : "") : "") +
      ' class="' +
      classes.join(" ") +
      '"' +
      (animKey ? ' data-anim-key="' + gamesEsc(animKey) + '"' : "") +
      ' aria-label="' +
      label +
      '" title="' +
      label +
      '">' +
      '<span class="cvet-corner cvet-corner--tl">' +
      symbol +
      "</span>" +
      '<span class="cvet-oval' +
      (wild ? " cvet-oval--wild" : "") +
      '"></span>' +
      '<span class="cvet-center">' +
      symbol +
      "</span>" +
      '<span class="cvet-corner cvet-corner--br">' +
      symbol +
      "</span>" +
      '<span class="cvet-id">' +
      gamesEsc(card && card.id != null ? "#" + card.id : "") +
      "</span></" +
      tag +
      ">"
    );
  }

  function cvetBackHtml(attrs) {
    const tag = attrs ? "button" : "span";
    return (
      "<" +
      tag +
      (attrs ? ' type="button" ' + attrs : "") +
      ' class="cvet-card cvet-card--back" aria-label="Колода" title="Взять карту">' +
      '<span class="cvet-oval cvet-oval--back"></span>' +
      '<span class="cvet-back-mark">G</span></' +
      tag +
      ">"
    );
  }

  function cvetBoardHtml(table, view) {
    const top = view.top || { color: view.current, value: "?" };
    const pending = state.gameCvetColorCard;
    const current = String(view.current || "R").toUpperCase();
    const playable = Array.isArray(view.playable) ? view.playable.map(Number) : [];
    const hand = Array.isArray(view.hand) ? view.hand : [];
    const counts = Array.isArray(view.counts) ? view.counts : [];
    const mine = gamesMyTurn(table, view);
    const canDraw = mine && Boolean(view.canDraw);
    const handHtml = hand.length
      ? hand
          .map((card) => {
            const id = Number(card.id);
            const isPlayable = mine && playable.indexOf(id) >= 0;
            const chosen = pending && Number(pending.id) === id;
            return cvetCardHtml(
              card,
              isPlayable ? 'data-gcvet="' + id + '"' : "",
              chosen ? "is-chosen" : isPlayable ? "is-playable" : "is-dim",
              !isPlayable,
              "cvet:hand:" + id
            );
          })
          .join("")
      : '<span class="games-placeholder">Карт нет</span>';
    const colors = pending
      ? '<div class="cvet-colors">' +
        ["R", "Y", "G", "B"]
          .map(
            (color) =>
              '<button type="button" class="btn tiny cvet-pick cvet-pick--' +
              color.toLowerCase() +
              '" data-gcolor="' +
              color +
              '">' +
              gamesEsc(GAME_CVET_COLORS[color]) +
              "</button>"
          )
          .join("") +
        '<button type="button" class="btn ghost tiny" data-gact="cancel-color">Отмена</button></div>'
      : "";
    return (
      '<div class="cvet-table">' +
      '<div class="cvet-board">' +
      '<div class="cvet-pile">' +
      '<div class="cvet-deck">' +
      cvetBackHtml(canDraw ? 'data-gact="cvet-draw"' : "") +
      '<span class="cvet-deck-badge">' +
      gamesEsc(view.deck || 0) +
      "</span></div>" +
      '<span class="cvet-pile-label">Колода</span></div>' +
      '<div class="cvet-pile">' +
      '<div class="cvet-discard cvet-tone--' +
      current.toLowerCase() +
      '">' +
      cvetCardHtml(
        top,
        "",
        "cvet-card--lg",
        false,
        "cvet:top:" +
          current +
          ":" +
          String((top && top.value) || "") +
          ":" +
          String(view.discardCount || 0)
      ) +
      "</div>" +
      '<span class="cvet-pile-label">Сброс · ' +
      gamesEsc(cvetColorName(current)) +
      "</span></div>" +
      "</div>" +
      '<div class="cvet-meta">' +
      '<span class="durak-chip">Цвет: ' +
      gamesEsc(cvetColorName(current)) +
      "</span>" +
      '<span class="durak-chip">Колода: ' +
      gamesEsc(view.deck || 0) +
      "</span>" +
      '<span class="durak-chip">Сброс: ' +
      gamesEsc(view.discardCount || 0) +
      "</span>" +
      '<span class="durak-chip">' +
      (Number(view.direction) < 0 ? "против часовой" : "по часовой") +
      "</span>" +
      counts
        .map(
          (count, index) =>
            '<span class="durak-chip' +
            (Number(index) === Number(table.yourSeat) ? " is-you" : "") +
            '">' +
            gamesEsc(gameSeatName(table, index)) +
            ": " +
            gamesEsc(count) +
            (Array.isArray(view.shoutReady) && view.shoutReady.indexOf(index) >= 0
              ? " · Последняя!"
              : "") +
            "</span>"
        )
        .join("") +
      "</div>" +
      "</div>" +
      colors +
      '<div class="cvet-hand">' +
      handHtml +
      "</div>" +
      '<p class="games-hint">' +
      (view.drew === table.yourSeat
        ? "Вы добрали карту — сыграйте её или пропустите ход"
        : "Играйте карту того же цвета или значения") +
      (view.shoutPending === table.yourSeat ? " · скорее кричите «Последняя!»" : "") +
      "</p>" +
      "</div>"
    );
  }

  function kozelSuitLabel(suit) {
    const text = String(suit || "").toUpperCase();
    // Козырь может быть мастью или целым цветом (если открылся джокер).
    if (text === "R") {
      return "♥♦";
    }
    if (text === "B") {
      return "♠♣";
    }
    return GAME_SUITS[text] || text || "—";
  }

  function kozelIsRedTrump(trump) {
    const text = String(trump || "").toUpperCase();
    return text === "H" || text === "D" || text === "R";
  }

  function kozelDeckHtml(view) {
    const total = Math.max(0, Number(view.deckLeft) || 0);
    const trumpCard = String(view.trumpCard || "");
    const caption = trumpCard ? "Открытая карта" : "Колода пуста";
    if (!total && !trumpCard) {
      return (
        '<div class="kozel-pile kozel-deck is-empty">' +
        '<span class="kozel-deck-ghost">' +
        gamesEsc(kozelSuitLabel(view.trump)) +
        "</span>" +
        '<span class="kozel-pile-caption">Колода пуста</span>' +
        "</div>"
      );
    }
    const closed = trumpCard ? Math.max(0, total - 1) : total;
    const layers = closed ? Math.max(1, Math.min(5, Math.ceil(closed / 3))) : 0;
    let backs = "";
    for (let index = 0; index < layers; index += 1) {
      backs +=
        '<span class="kozel-deck-back" style="transform: translate(' +
        -index * 2 +
        "px, " +
        -index * 2 +
        'px)"></span>';
    }
    return (
      '<div class="kozel-pile kozel-deck' +
      (total <= 1 ? " is-last" : "") +
      '">' +
      (trumpCard ? '<span class="kozel-deck-trump">' + gamesCardHtml(trumpCard) + "</span>" : "") +
      (backs ? '<span class="kozel-deck-stack">' + backs + "</span>" : "") +
      (total ? '<span class="kozel-deck-badge">' + gamesEsc(total) + "</span>" : "") +
      '<span class="kozel-pile-caption">' +
      gamesEsc(caption) +
      "</span></div>"
    );
  }

  function kozelTrumpBadgeHtml(view) {
    const trump = String(view.trump || "");
    const red = kozelIsRedTrump(trump);
    const colorTrump = trump === "R" || trump === "B";
    return (
      '<div class="kozel-trump-badge' +
      (red ? " is-red" : "") +
      '"><span class="kozel-trump-suit">' +
      gamesEsc(kozelSuitLabel(trump)) +
      '</span><span class="kozel-trump-caption">' +
      (colorTrump ? "козырь-цвет" : "козырь") +
      "</span></div>"
    );
  }

  // Стопки взяток, очки раунда и штрафные «глазки» каждого места.
  function kozelScoreHtml(table, view) {
    const eyes = Array.isArray(view.eyes) ? view.eyes : [];
    const points = Array.isArray(view.points) ? view.points : [];
    const piles = Array.isArray(view.piles) ? view.piles : [];
    const target = Math.max(1, Number(view.target) || 12);
    const seats = Array.isArray(table.seats) ? table.seats : [];
    if (!seats.length) {
      return "";
    }
    return (
      '<div class="kozel-score">' +
      seats
        .map((info, index) => {
          const value = Number(eyes[index] || 0);
          const danger = value >= target - 4;
          return (
            '<span class="kozel-score-item' +
            (danger ? " is-danger" : "") +
            (Number(index) === Number(table.yourSeat) ? " is-you" : "") +
            '">' +
            gamesEsc(gameSeatName(table, index)) +
            " · " +
            gamesEsc(Number(points[index] || 0)) +
            " очк. · " +
            gamesEsc(Number(piles[index] || 0)) +
            " карт · глазки " +
            gamesEsc(value) +
            "/" +
            gamesEsc(target) +
            "</span>"
          );
        })
        .join("") +
      "</div>"
    );
  }

  function kozelBoardHtml(table, view) {
    const hand = Array.isArray(view.hand) ? view.hand : [];
    const playable = Array.isArray(view.playable) ? view.playable : [];
    const attack = Array.isArray(view.attack) ? view.attack : [];
    const defense = Array.isArray(view.defense) ? view.defense : [];
    const covers = view.covers && typeof view.covers === "object" ? view.covers : {};
    const mine = gamesMyTurn(table, view);
    const covering = Boolean(mine) && view.phase === "defend";
    const handHtml = hand.length
      ? hand
          .map((card) => {
            const canPlay = mine && playable.indexOf(card) >= 0;
            const extra = canPlay ? "is-playable" : mine ? "is-blocked" : "is-dim";
            return gamesCardButton(
              card,
              (canPlay ? 'data-gkozel="' + gamesEsc(card) + '" ' : "") +
                'data-anim-key="kozel:hand:' +
                gamesEsc(card) +
                '"',
              extra,
              !canPlay
            );
          })
          .join("")
      : '<span class="games-placeholder">Карт нет — раунд закончен</span>';
    // Стол показываем парами: атакующая карта и её отбой (если он уже положен).
    const tableHtml = attack.length
      ? attack
          .map((item) => {
            const cover = defense.find((entry) => String(entry.target) === String(item.card));
            const classes = ["kozel-trick-card"];
            if (covering && !cover) {
              classes.push("is-target");
            }
            return (
              '<div class="kozel-pair" data-anim-key="kozel:pair:' +
              gamesEsc(item.card) +
              ":" +
              gamesEsc(cover ? cover.card : "-") +
              '">' +
              '<div class="' +
              classes.join(" ") +
              '">' +
              gamesCardHtml(item.card) +
              '<span class="kozel-trick-name">' +
              gamesEsc(gameSeatName(table, item.seat)) +
              (item.transfer ? " · перевод" : "") +
              "</span></div>" +
              '<span class="kozel-pair-arrow">' +
              (cover ? "→" : "·") +
              "</span>" +
              '<div class="kozel-trick-card is-cover' +
              (cover ? "" : " is-empty") +
              '">' +
              (cover
                ? gamesCardHtml(cover.card) +
                  '<span class="kozel-trick-name">' +
                  gamesEsc(gameSeatName(table, cover.seat)) +
                  "</span>"
                : '<span class="kozel-trick-name">не побита</span>') +
              "</div></div>"
            );
          })
          .join("")
      : '<span class="games-placeholder">' +
        (Number(view.deckLeft) ? "Стол пуст — ждём захода" : "Стол пуст") +
        "</span>";
    const restriction = view.restriction && typeof view.restriction === "object" ? view.restriction : {};
    let hint;
    if (table.finished) {
      hint = "Партия завершена.";
    } else if (mine) {
      hint = String(restriction.text || "Выберите карту.");
    } else {
      hint = "Ждём хода: " + gameSeatName(table, view.turn) + ".";
    }
    return (
      '<div class="kozel-table">' +
      '<div class="kozel-table-head">' +
      '<span class="durak-chip">Раунд ' +
      gamesEsc(view.round || 1) +
      " · взятка " +
      gamesEsc((Number(view.trickNumber) || 0) + 1) +
      "</span>" +
      '<span class="durak-chip">Козырь: ' +
      gamesEsc(kozelSuitLabel(view.trump)) +
      "</span>" +
      '<span class="durak-chip">Колода: ' +
      gamesEsc(Number(view.deckLeft) || 0) +
      "</span>" +
      '<span class="durak-chip">Штрафы до ' +
      gamesEsc(view.target || 0) +
      "</span>" +
      (Number(view.stake) > 1
        ? '<span class="durak-chip is-alert">Ставка ×' + gamesEsc(view.stake) + "</span>"
        : "") +
      "</div>" +
      kozelScoreHtml(table, view) +
      '<div class="kozel-field">' +
      '<div class="kozel-piles">' +
      kozelDeckHtml(view) +
      kozelTrumpBadgeHtml(view) +
      "</div>" +
      '<div class="kozel-trick">' +
      tableHtml +
      "</div></div>" +
      (view.trumpChanged
        ? '<p class="kozel-note">Козырь сменился: ' +
          gamesEsc(kozelSuitLabel(view.trump)) +
          (view.lastTrumpChange ? " · " + gamesEsc(view.lastTrumpChange) : "") +
          "</p>"
        : "") +
      '<p class="games-hint kozel-hint">' +
      gamesEsc(hint) +
      "</p>" +
      '<div class="durak-hand kozel-hand">' +
      handHtml +
      "</div></div>"
    );
  }

  function pokerChipList(amount) {
    const value = Math.max(0, Math.round(Number(amount) || 0));
    const denoms = [500, 100, 25, 5, 1];
    const list = [];
    let left = value;
    denoms.forEach((denom) => {
      let count = Math.floor(left / denom);
      left -= count * denom;
      count = Math.min(count, 4);
      for (let index = 0; index < count; index += 1) {
        list.push(denom);
      }
    });
    return list.slice(0, 8);
  }

  function pokerChipsHtml(amount, extraClass) {
    const value = Math.max(0, Math.round(Number(amount) || 0));
    const chips = pokerChipList(value)
      .map((denom) => '<span class="poker-chip is-' + denom + '"></span>')
      .join("");
    return (
      '<span class="poker-chips' +
      (extraClass ? " " + extraClass : "") +
      '">' +
      (chips || '<span class="poker-chip is-empty"></span>') +
      '<span class="poker-chips-label">' +
      gamesEsc(value) +
      "</span></span>"
    );
  }


  function pokerBoardHtml(table, view) {
    const board = Array.isArray(view.board) ? view.board : [];
    const slots = [];
    for (let index = 0; index < 5; index += 1) {
      slots.push(
        board[index]
          ? gamesCardHtml(
              board[index],
              'data-anim-key="poker:board:' + index + ":" + gamesEsc(board[index]) + '"'
            )
          : '<span class="poker-slot"></span>'
      );
    }
    const deckLeft = Math.max(0, Number(view.deckLeft || 0));
    const discard = Math.max(0, Number(view.discardCount || 0));
    const pot = Math.max(0, Number(view.pot || 0));
    const street = String(view.streetLabel || view.street || "");
    const mode = String(view.modeLabel || view.mode || "");
    const blinds = view.blinds || { sb: 10, bb: 20 };
    const deckLayers = Math.max(1, Math.min(5, Math.ceil(deckLeft / 10)));
    let deckHtml = "";
    for (let index = 0; index < deckLayers; index += 1) {
      deckHtml +=
        '<span class="poker-deck-card" style="transform: translate(' +
        -index * 2 +
        "px, " +
        -index * 2 +
        'px)"></span>';
    }
    const head =
      '<div class="poker-meta">' +
      '<span class="durak-chip">' + gamesEsc(mode) + "</span>" +
      '<span class="durak-chip">Улица: ' + gamesEsc(street) + "</span>" +
      '<span class="durak-chip">Раздача №' + gamesEsc(view.handNo || 0) + "</span>" +
      '<span class="durak-chip">Блайнды ' +
      gamesEsc(blinds.sb) +
      "/" +
      gamesEsc(blinds.bb) +
      "</span>" +
      (String(view.mode) === "draw"
        ? '<span class="durak-chip">Анте ' + gamesEsc(view.ante || 0) + "</span>"
        : "") +
      '<span class="durak-chip">В колоде: ' + gamesEsc(deckLeft) + "</span>" +
      (discard ? '<span class="durak-chip">Обменяно: ' + gamesEsc(discard) + "</span>" : "") +
      "</div>";
    const tableHtml =
      '<div class="poker-table">' +
      '<div class="poker-table-rail"></div>' +
      '<div class="poker-middle">' +
      '<div class="poker-deck" title="Колода">' +
      '<span class="poker-deck-stack">' + deckHtml + "</span>" +
      '<span class="poker-deck-badge">' + gamesEsc(deckLeft) + "</span>" +
      '<span class="poker-deck-caption">колода</span>' +
      "</div>" +
      '<div class="poker-center">' +
      '<div class="poker-pot">' +
      pokerChipsHtml(pot, "is-pot") +
      '<span class="poker-pot-label">Банк</span>' +
      "</div>" +
      '<div class="poker-board">' + slots.join("") + "</div>" +
      "</div>" +
      '<div class="poker-side">' +
      (view.handActive
        ? '<span class="poker-side-chip">до колла</span><span class="poker-side-value">' +
          gamesEsc(view.toCall || 0) +
          "</span>"
        : "") +
      "</div>" +
      "</div></div>";
    const hand = Array.isArray(view.hand) ? view.hand : [];
    const canDraw = Boolean(view.canDraw);
    const picked = Array.isArray(state.gameDraw) ? state.gameDraw : [];
    const handHtml = hand.length
      ? hand
          .map((card, index) => {
            const chosen = picked.indexOf(index) >= 0;
            return gamesCardButton(
              card,
              (canDraw ? 'data-gpcard="' + index + '" ' : "") +
                'data-anim-key="poker:hand:' +
                index +
                ":" +
                gamesEsc(card) +
                '"',
              chosen ? "is-discard" : canDraw ? "is-playable" : "",
              !canDraw
            );
          })
          .join("")
      : '<span class="games-placeholder">Карт нет</span>';
    const resultLine = view.result
      ? '<p class="games-hint">' + gamesEsc(view.result) + "</p>"
      : "";
    return (
      head +
      tableHtml +
      '<div class="poker-hand' +
      (canDraw ? " is-drawing" : "") +
      '">' +
      handHtml +
      "</div>" +
      resultLine
    );
  }

  // Экран результатов партии: фишки закончились, за столом остался один игрок
  // (или никого) — показываем итог, статистику и кнопки выхода.
  function pokerFinalHtml(table, view) {
    const info = view || {};
    const seats = table.seats || [];
    const you = table.yourSeat == null ? null : Number(table.yourSeat);
    const winner = info.winner == null ? null : Number(info.winner);
    const out = Array.isArray(info.out) ? info.out : [];
    const busted = you != null && Boolean(out[you]);
    const won = you != null && winner === you;
    const title = won ? "Победа" : you != null ? "Поражение" : "Партия завершена";
    const reason = won
      ? "У соперников закончились фишки."
      : busted
        ? "Закончились фишки — вы выбыли из партии."
        : String(table.result || info.result || "");
    const stats = info.stats || {};
    const hands = Number(stats.hands == null ? info.handNo || 0 : stats.hands) || 0;
    const biggest = Number(stats.biggestPot == null ? info.biggestPot || 0 : stats.biggestPot) || 0;
    const active = Number(stats.activeSeats == null ? 0 : stats.activeSeats) || 0;
    const total = Number(stats.seats == null ? seats.length : stats.seats) || seats.length;
    const stack = you == null ? 0 : Number((info.stacks || [])[you] || 0) || 0;
    const rows = [
      ["Раздач", hands],
      ["Наибольший банк", biggest],
      ["Мест осталось", active + " из " + total],
    ];
    if (you != null) {
      rows.push(["Ваш стек", stack + " фишек"]);
    }
    const buttons = [];
    if (gameIsHost(table)) {
      buttons.push(
        '<button class="btn primary tiny" type="button" data-act="restart">Новая игра</button>'
      );
    }
    buttons.push('<button class="btn ghost tiny" type="button" data-act="close-table">В меню</button>');
    return (
      '<div class="poker-final' +
      (won ? " is-win" : you != null ? " is-lose" : "") +
      '">' +
      '<p class="poker-final-title">' +
      gamesEsc(title) +
      "</p>" +
      '<p class="poker-final-reason">' +
      gamesEsc(reason) +
      "</p>" +
      '<dl class="poker-final-stats">' +
      rows
        .map(
          (row) =>
            "<div><dt>" + gamesEsc(row[0]) + "</dt><dd>" + gamesEsc(row[1]) + "</dd></div>"
        )
        .join("") +
      "</dl>" +
      '<div class="poker-final-actions">' +
      buttons.join("") +
      "</div></div>"
    );
  }

  function pokerActionsHtml(table, view) {
    if (table.finished) {
      return pokerFinalHtml(table, view);
    }
    if (table.yourSeat == null) {
      return '<p class="games-hint">Вы наблюдаете за партией.</p>';
    }
    const buttons = [];
    const hints = [];
    let raiseShown = false;
    if (view.canDraw) {
      const picked = Array.isArray(state.gameDraw) ? state.gameDraw : [];
      buttons.push(
        '<button class="btn primary tiny" type="button" data-gpact="gp-draw">Обменять' +
          (picked.length ? " (" + picked.length + ")" : "") +
          "</button>"
      );
      hints.push(
        picked.length
          ? "Выбрано карт: " + picked.length + " — нажмите «Обменять»."
          : "Кликните карты, которые нужно заменить, и нажмите «Обменять»."
      );
    }
    if (view.canAct) {
      buttons.push('<button class="btn ghost tiny" type="button" data-gpact="gp-fold">Пас</button>');
      if (view.canCheck) {
        buttons.push('<button class="btn ghost tiny" type="button" data-gpact="gp-check">Чек</button>');
      } else {
        buttons.push(
          '<button class="btn primary tiny" type="button" data-gpact="gp-call">Колл ' +
            gamesEsc(view.toCall || 0) +
            "</button>"
        );
      }
      if (view.canRaise) {
        buttons.push('<button class="btn ghost tiny" type="button" data-gpact="gp-raise">Рейз</button>');
        buttons.push(
          '<button class="btn ghost tiny" type="button" data-gpact="gp-allin">Олл-ин ' +
            gamesEsc(view.maxRaise || 0) +
            "</button>"
        );
      }
      const bounds = pokerRaiseBounds(view);
      if (state.gameRaise == null) {
        state.gameRaise = bounds.min;
      }
      let value = Number(state.gameRaise);
      if (!Number.isFinite(value)) {
        value = bounds.min;
      }
      value = Math.max(bounds.min, Math.min(bounds.max, Math.round(value)));
      state.gameRaise = value;
      const raiseText = pokerRaiseText(bounds);
      const raiseError = String(state.gameRaiseError || "");
      raiseShown = true;
      buttons.push(
        '<div class="poker-raise' +
          (raiseError ? " is-invalid" : "") +
          '">' +
          '<input type="range" data-gpraise min="' +
          bounds.min +
          '" max="' +
          bounds.max +
          '" step="10" value="' +
          value +
          '" aria-label="Размер ставки">' +
          '<span class="poker-raise-field">' +
          '<input type="number" id="gp-raise-input" data-gpraise-input class="poker-raise-input' +
          (raiseError ? " is-invalid" : "") +
          '" inputmode="numeric" min="' +
          bounds.min +
          '" max="' +
          bounds.max +
          '" step="1" value="' +
          gamesEsc(raiseText) +
          '" aria-label="Ставка числом"' +
          (raiseError ? ' aria-invalid="true"' : "") +
          ">" +
          '<span class="poker-raise-unit">фишек</span>' +
          "</span>" +
          "</div>"
      );
      hints.push(
        "Ваш ход: банк " +
          gamesEsc(view.pot || 0) +
          ", до колла " +
          gamesEsc(view.toCall || 0) +
          ", минимальный рейз " +
          gamesEsc(bounds.min) +
          ", максимум " +
          gamesEsc(bounds.max) +
          "."
      );
    } else if (view.handActive) {
      hints.push(
        view.turn == null
          ? "Идёт торговля."
          : "Ждём хода: " + gameSeatName(table, view.turn) + "."
      );
    }
    if (view.canNext) {
      buttons.push(
        '<button class="btn primary tiny" type="button" data-gpact="gp-next">Следующая раздача</button>'
      );
      if (view.result) {
        hints.push(view.result);
      }
    }
    if (view.youOut) {
      hints.push("Вы выбыли: закончились фишки. Партия идёт без вас.");
    }
    if (!buttons.length && !hints.length) {
      hints.push("Ждём соперников.");
    }
    const row = buttons.length ? '<div class="games-action-row">' + buttons.join("") + "</div>" : "";
    const raiseError = raiseShown ? String(state.gameRaiseError || "") : "";
    const errorLine =
      '<p class="games-hint poker-raise-error" data-gpraise-error' +
      (raiseError ? "" : " hidden") +
      ">" +
      gamesEsc(raiseError) +
      "</p>";
    return (
      row +
      errorLine +
      hints.map((text) => '<p class="games-hint">' + gamesEsc(text) + "</p>").join("")
    );
  }
  // ------------------------------------------------------ ставка в покере
  // Границы рейза приходят из движка: min — текущая ставка плюс минимальный
  // подъём, max — весь стек места с учётом уже поставленного в этот круг.
  function pokerRaiseBounds(view) {
    const min = Math.max(0, Math.round(Number(view && view.minRaise) || 0));
    const max = Math.max(min, Math.round(Number(view && view.maxRaise) || 0));
    return { min: min, max: max };
  }

  // Текст поля ввода: пока пользователь печатает — его текст как есть,
  // иначе зафиксированное значение (или минимум, если ставка не выбрана).
  function pokerRaiseText(bounds) {
    if (state.gameRaiseRaw != null) {
      return String(state.gameRaiseRaw);
    }
    const value = Number(state.gameRaise);
    if (!Number.isFinite(value)) {
      return String(bounds.min);
    }
    return String(Math.max(bounds.min, Math.min(bounds.max, Math.round(value))));
  }

  // Разбор и проверка ставки: только целое число в границах [min, max].
  function pokerRaiseValidate(text, bounds) {
    const clean = String(text == null ? "" : text)
      .replace(/\s+/g, "")
      .replace(",", ".");
    if (!clean) {
      return { ok: false, value: 0, error: "Введите сумму ставки" };
    }
    if (!/^\d+$/.test(clean)) {
      return { ok: false, value: 0, error: "Нужно целое число фишек" };
    }
    const value = Number(clean);
    if (!Number.isFinite(value)) {
      return { ok: false, value: 0, error: "Нужно целое число фишек" };
    }
    if (value < bounds.min) {
      return { ok: false, value: value, error: "Минимальный рейз — " + bounds.min };
    }
    if (value > bounds.max) {
      return { ok: false, value: value, error: "Максимум — " + bounds.max + " фишек" };
    }
    return { ok: true, value: value, error: "" };
  }

  function pokerRaiseInput() {
    return ui.gamesActions ? ui.gamesActions.querySelector("[data-gpraise-input]") : null;
  }

  function pokerRaiseSlider() {
    return ui.gamesActions ? ui.gamesActions.querySelector("[data-gpraise]") : null;
  }

  // Подсветка ошибки без перерисовки: красная рамка и строка с причиной.
  function pokerRaisePaint(error) {
    const host = ui.gamesActions;
    if (!host) {
      return;
    }
    const message = String(error || "");
    const input = pokerRaiseInput();
    if (input) {
      input.classList.toggle("is-invalid", Boolean(message));
      input.setAttribute("aria-invalid", message ? "true" : "false");
    }
    const box = host.querySelector(".poker-raise");
    if (box) {
      box.classList.toggle("is-invalid", Boolean(message));
    }
    const line = host.querySelector("[data-gpraise-error]");
    if (line) {
      line.textContent = message;
      line.hidden = !message;
    }
  }

  function pokerRaiseSyncSlider(value) {
    const slider = pokerRaiseSlider();
    if (!slider) {
      return;
    }
    const bounds = pokerRaiseBounds(gameStateOf(state.gameTable));
    slider.value = String(Math.max(bounds.min, Math.min(bounds.max, Math.round(value))));
  }

  function pokerRaiseSyncField(text) {
    const input = pokerRaiseInput();
    if (!input || input.value === String(text)) {
      return;
    }
    input.value = String(text);
  }

  // Ползунок → поле: значение сразу попадает и в состояние, и в поле ввода.
  function pokerRaiseFromSlider(field) {
    const bounds = pokerRaiseBounds(gameStateOf(state.gameTable));
    const value = Math.round(Number(field && field.value));
    if (!Number.isFinite(value)) {
      return;
    }
    state.gameRaise = Math.max(bounds.min, Math.min(bounds.max, value));
    state.gameRaiseRaw = null;
    state.gameRaiseError = "";
    pokerRaiseSyncField(String(state.gameRaise));
    pokerRaisePaint("");
  }

  // Печать в поле: ползунок догоняет ввод, а ошибку показываем только при
  // фиксации (Enter, blur или «Рейз»), чтобы не мешать набору.
  function pokerRaiseFromTyping(input) {
    state.gameRaiseRaw = String(input.value);
    state.gameRaiseCaret = input.selectionStart;
    const bounds = pokerRaiseBounds(gameStateOf(state.gameTable));
    const parsed = pokerRaiseValidate(state.gameRaiseRaw, bounds);
    state.gameRaiseError = "";
    pokerRaisePaint("");
    if (parsed.ok) {
      state.gameRaise = parsed.value;
      pokerRaiseSyncSlider(parsed.value);
    }
  }

  // Фиксация ввода: применяем значение или показываем причину отказа.
  function pokerRaiseCommit(text) {
    const bounds = pokerRaiseBounds(gameStateOf(state.gameTable));
    const source = String(text == null ? "" : text);
    const parsed = pokerRaiseValidate(source, bounds);
    if (!parsed.ok) {
      state.gameRaiseRaw = source;
      state.gameRaiseError = parsed.error;
      pokerRaisePaint(parsed.error);
      return false;
    }
    state.gameRaise = parsed.value;
    state.gameRaiseRaw = null;
    state.gameRaiseError = "";
    pokerRaiseSyncSlider(parsed.value);
    pokerRaiseSyncField(String(parsed.value));
    pokerRaisePaint("");
    return true;
  }

  function resetGameRaise() {
    state.gameRaise = null;
    state.gameRaiseRaw = null;
    state.gameRaiseError = "";
    state.gameRaiseCaret = null;
  }

  // После перерисовки (сходил бот, пришёл WebSocket) возвращаем фокус в поле,
  // иначе ввод терялся посреди набора.
  function pokerRaiseRestoreFocus() {
    const input = pokerRaiseInput();
    if (!input) {
      state.gameRaiseFocus = false;
      return;
    }
    const active = document.activeElement === input;
    if (!state.gameRaiseFocus && !active) {
      return;
    }
    if (!active) {
      try {
        input.focus({ preventScroll: true });
      } catch (err) {
        state.gameRaiseFocus = false;
        return;
      }
    }
    state.gameRaiseFocus = true;
    try {
      if (state.gameRaiseCaret == null) {
        input.select();
      } else {
        input.setSelectionRange(state.gameRaiseCaret, state.gameRaiseCaret);
      }
    } catch (err) {
      // input[type="number"] в части браузеров не поддерживает выделение.
    }
  }



  function gameActionsHtml(table, view) {
    if (!table.started) {
      return '<p class="games-hint">Партия ещё не началась.</p>';
    }
    // Покер рисует и итоговый экран партии, поэтому обрабатывается раньше
    // общей заглушки «Партия завершена».
    if (table.gameId === "poker") {
      return pokerActionsHtml(table, view || {});
    }
    if (table.finished) {
      return '<p class="games-hint">Партия завершена. Хозяин стола может начать новую.</p>';
    }
    if (table.yourSeat == null) {
      return '<p class="games-hint">Вы наблюдаете за партией.</p>';
    }
    const info = view || {};
    const buttons = [];
    const hints = [];
    if (table.gameId === "battleship" && info.phase === "place") {
      const ready = Boolean(info.ready && info.ready[table.yourSeat]);
      const remaining = battleshipRemaining(info);
      if (ready) {
        hints.push("Флот готов, ждём соперника.");
      } else {
        buttons.push('<button class="btn ghost tiny" type="button" data-gact="bs-rotate">Повернуть</button>');
        buttons.push('<button class="btn ghost tiny" type="button" data-gact="bs-random">Случайно</button>');
        buttons.push('<button class="btn ghost tiny" type="button" data-gact="bs-clear">Очистить</button>');
        buttons.push(
          '<button class="btn primary tiny" type="button" data-gact="bs-ready"' +
            (remaining.length ? " disabled" : "") +
            ">Готово</button>"
        );
        hints.push("Кликните по своей сетке, чтобы поставить корабль.");
      }
    } else if (table.gameId === "durak") {
      const transfer = durakTransferInfo(info);
      const pairs = Array.isArray(info.table) ? info.table : [];
      const unbeaten = pairs.length > 0 && !pairs.some((pair) => pair && pair.defend);
      const defending =
        table.yourSeat != null &&
        !table.finished &&
        Number(info.defender) === Number(table.yourSeat) &&
        Number(info.turn) === Number(table.yourSeat);
      if (info.canTake) {
        buttons.push('<button class="btn primary tiny" type="button" data-gact="durak-take">Взять</button>');
      }
      if (info.canPass) {
        buttons.push('<button class="btn ghost tiny" type="button" data-gact="durak-pass">Бито</button>');
      }
      // В переводном режиме кнопка видна всегда, когда вы отбиваетесь и стол не отбит:
      // если перевод недоступен, она неактивна и объясняет причину в подсказке.
      if (transfer.mode === "transfer" && defending && unbeaten) {
        const title = transfer.allowed
          ? "Перевести на " + durakTransferTargetName(table, transfer)
          : transfer.reason || "Перевод недоступен";
        const label = transfer.allowed
          ? state.gameTransfer
            ? "Перевод: вкл"
            : "Перевод: выкл"
          : "Перевод";
        buttons.push(
          '<button class="btn ghost tiny durak-transfer-btn" type="button" data-gact="durak-transfer"' +
            (transfer.allowed ? "" : " disabled") +
            ' title="' +
            gamesEsc(title) +
            '">' +
            gamesEsc(label) +
            "</button>"
        );
      }
      hints.push(durakHintText(table, info));
    } else if (table.gameId === "cvetosbros") {
      if (info.canDraw) {
        buttons.push(
          '<button class="btn ghost tiny" type="button" data-gact="cvet-draw">Взять карту</button>'
        );
      }
      if (info.canPass) {
        buttons.push(
          '<button class="btn ghost tiny" type="button" data-gact="cvet-pass">Пропустить</button>'
        );
      }
      if (info.canShout) {
        buttons.push(
          '<button class="btn primary tiny" type="button" data-gact="cvet-shout">Последняя!</button>'
        );
      }
      if (!buttons.length) {
        hints.push(gamesMyTurn(table, info) ? "Выберите карту." : "Ждём соперника.");
      }
    } else if (table.gameId === "backgammon") {
      const moves = Array.isArray(info.moves) ? info.moves : [];
      const selected = typeof state.gameSelection === "number" ? state.gameSelection : null;
      const canBearOff =
        selected != null && moves.some((move) => Number(move.from) === selected && Number(move.to) >= 24);
      if (canBearOff) {
        buttons.push(
          '<button class="btn primary tiny" type="button" data-gbgoff="1">Сбросить в дом</button>'
        );
      }
      if (info.canPass) {
        buttons.push('<button class="btn ghost tiny" type="button" data-gact="bg-pass">Пас</button>');
      }
      hints.push(info.hint || (gamesMyTurn(table, info) ? "Выберите шашку, затем подсвеченный пункт." : "Ждём соперника."));
    } else if (table.gameId === "chess") {
      hints.push("Выберите фигуру, затем клетку назначения.");
    } else if (table.gameId === "checkers") {
      hints.push("Выберите шашку, затем клетку назначения.");
    } else if (table.gameId === "tictactoe") {
      hints.push(gamesMyTurn(table, info) ? "Кликните по пустой клетке." : "Ждём хода соперника.");
    } else if (table.gameId === "kozel") {
      const restriction = info.restriction && typeof info.restriction === "object" ? info.restriction : {};
      if (info.canTake && gamesMyTurn(table, info)) {
        buttons.push(
          '<button class="btn ghost tiny" type="button" data-gact="kozel-take">Взять взятку</button>'
        );
      }
      if (gamesMyTurn(table, info)) {
        hints.push(String(restriction.text || "Кликните карту для хода."));
      } else {
        hints.push("Ждём хода: " + gameSeatName(table, info.turn) + ".");
      }
    }
    const row = buttons.length ? '<div class="games-action-row">' + buttons.join("") + "</div>" : "";
    return row + hints.map((text) => '<p class="games-hint">' + gamesEsc(text) + "</p>").join("");
  }

  async function performGameAct(action) {
    const table = state.gameTable;
    if (!table || !table.id) {
      return null;
    }
    const body = Object.assign({ peerId: gamesPeerId() }, action || {});
    const data = await gameRequest("/tables/" + encodeURIComponent(table.id) + "/act", "POST", body);
    if (!data || !data.id) {
      return null;
    }
    state.gameTable = data;
    state.gameSelection = null;
    state.gameTransfer = false;
    state.gameCvetColorCard = null;
    state.gameDraw = [];
    resetGameRaise();
    if (action && action.ships) {
      state.gamePlacement = null;
    }
    renderGameTable();
    gamePollResume();
    return data;
  }

  async function createGameTable(quick) {
    const spec = ensureGameForm();
    if (!spec) {
      showToast("Сначала выберите игру");
      return;
    }
    const form = state.gameForm;
    const data = await gameRequest("/tables", "POST", {
      peerId: gamesPeerId(),
      name: gamesPlayerName(),
      gameId: spec.id,
      players: form.players,
      bots: quick ? Math.max(0, form.players - 1) : form.bots,
      botLevel: form.botLevel,
      options: form.options,
    });
    if (!data || !data.id) {
      return;
    }
    state.gameTable = data;
    state.gameSelection = null;
    state.gamePlacement = null;
    state.gameDetached = "";
    if (quick) {
      const started = await gameRequest(
        "/tables/" + encodeURIComponent(data.id) + "/start",
        "POST",
        { peerId: gamesPeerId() }
      );
      if (started && started.id) {
        state.gameTable = started;
      }
    }
    renderGamesLobby();
    renderGameTable();
    gamePollResume();
    refreshGameLobby();
  }

  async function runGameTableAct(act, source) {
    const table = state.gameTable;
    if (!table || !table.id) {
      return;
    }
    const id = encodeURIComponent(table.id);
    const peer = encodeURIComponent(gamesPeerId());
    if (act === "start" || act === "restart") {
      state.celebrated = "";
      state.gameDraw = [];
      resetGameRaise();
    }
    if (act === "close-table") {
      // «К списку»: стол продолжает жить на сервере (боты доигрывают партию),
      // поэтому запоминаем его номер — иначе рассылка WebSocket тут же
      // открывала стол заново.
      state.gameDetached = table.id || "";
      state.gameTable = null;
      state.gameSelection = null;
      state.gamePlacement = null;
      state.gameCvetColorCard = null;
      state.gameTransfer = false;
      state.gameDraw = [];
      resetGameRaise();
      state.celebrated = "";
      gamePollStop();
      if (state.gameMiniWindow) {
        // В окне партии «К списку» возвращает в игровой зал внутри окна.
        state.gameMiniTable = "";
        state.gameMiniSig = "";
        gameMiniPollStop();
      }
      renderGamesLobby();
      renderGameTable();
      refreshGameLobby();
      return;
    }
    let path = "";
    let method = "POST";
    let body = { peerId: gamesPeerId() };
    if (act === "join") {
      path = "/tables/" + id + "/join";
      body.name = gamesPlayerName();
    } else if (act === "leave") {
      path = "/tables/" + id + "/leave";
    } else if (act === "add-bot") {
      path = "/tables/" + id + "/bot";
      body.count = 1;
      body.level = state.gameForm.botLevel || "medium";
    } else if (act === "remove-bot") {
      path = "/tables/" + id + "/bot/remove";
      const seat = Number(source && source.dataset ? source.dataset.seat : NaN);
      body.seat = Number.isFinite(seat) ? seat : null;
    } else if (act === "start") {
      path = "/tables/" + id + "/start";
    } else if (act === "restart") {
      path = "/tables/" + id + "/restart";
    } else if (act === "delete") {
      path = "/tables/" + id + "?peer=" + peer;
      method = "DELETE";
      body = null;
    } else {
      return;
    }
    const data = await gameRequest(path, method, body);
    if (!data) {
      return;
    }
    if (act === "leave" || act === "delete" || data.closed) {
      // Игрок вышел из-за стола или стол закрыт: окно партии больше не нужно.
      closeGameMiniWindow(table.id);
    }
    if (data.closed) {
      state.gameTable = null;
      if (state.gameDetached === table.id) {
        state.gameDetached = "";
      }
      state.gamePlacement = null;
    } else if (data.id) {
      state.gameTable = data;
      state.gameSelection = null;
      state.gamePlacement = null;
      state.gameCvetColorCard = null;
      state.gameTransfer = false;
    }
    renderGamesLobby();
    renderGameTable();
    gamePollResume();
    refreshGameLobby();
  }

  function onGamesClick(event) {
    const target = event.target.closest(
      "[data-gcell],[data-gsq],[data-gpick],[data-gto],[data-gbg],[data-gbgt],[data-gbgoff],[data-gship],[data-gbs]," +
        "[data-gpcard],[data-gplay],[data-gcvet],[data-gcolor],[data-gkozel]"
    );
    if (!target || !ui.gamesScreen || !ui.gamesScreen.contains(target)) {
      return onGamesAction(event);
    }
    const view = gameStateOf(state.gameTable);
    if (target.dataset.gcell != null) {
      performGameAct({ move: Number(target.dataset.gcell) });
      return;
    }
    if (target.dataset.gsq) {
      const square = String(target.dataset.gsq).toLowerCase();
      const legal = (view && view.legal) || {};
      const selected = state.gameSelection;
      if (selected && Array.isArray(legal[selected]) && legal[selected].indexOf(square) >= 0) {
        performGameAct({ from: selected, to: square, promotion: "q" });
        return;
      }
      state.gameSelection = Array.isArray(legal[square]) && legal[square].length ? square : null;
      renderGameTable();
      return;
    }
    if (target.dataset.gpick != null) {
      state.gameSelection = Number(target.dataset.gpick);
      renderGameTable();
      return;
    }
    if (target.dataset.gto != null) {
      if (state.gameSelection == null) {
        showToast("Сначала выберите шашку");
        return;
      }
      performGameAct({ from: state.gameSelection, to: Number(target.dataset.gto) });
      return;
    }
    if (target.dataset.gbg != null) {
      const index = Number(target.dataset.gbg);
      if (state.gameSelection === index) {
        state.gameSelection = null;
      } else {
        state.gameSelection = index;
      }
      renderGameTable();
      return;
    }
    if (target.dataset.gbgt != null) {
      let from = state.gameSelection;
      if (from == null && view && view.needEntry) {
        from = -1;
      }
      if (from == null) {
        showToast("Сначала выберите шашку");
        return;
      }
      performGameAct({ from: from, to: Number(target.dataset.gbgt) });
      return;
    }
    if (target.dataset.gbgoff != null) {
      if (state.gameSelection == null) {
        showToast("Сначала выберите шашку");
        return;
      }
      performGameAct({ from: state.gameSelection, to: 24 });
      return;
    }
    if (target.dataset.gship != null) {
      battleshipPlaceShip(Number(target.dataset.gship));
      return;
    }
    if (target.dataset.gbs != null) {
      performGameAct({ cell: Number(target.dataset.gbs) });
      return;
    }
    if (target.dataset.gpcard != null) {
      const index = Number(target.dataset.gpcard);
      const picked = Array.isArray(state.gameDraw) ? state.gameDraw.slice() : [];
      const at = picked.indexOf(index);
      if (at >= 0) {
        picked.splice(at, 1);
      } else {
        picked.push(index);
      }
      state.gameDraw = picked;
      renderGameTable();
      return;
    }
    if (target.dataset.gplay) {
      const action = { play: target.dataset.gplay };
      if (target.dataset.gtransfer === "1") {
        action.transfer = true;
      }
      performGameAct(action);
      return;
    }
    if (target.dataset.gcvet != null) {
      const id = Number(target.dataset.gcvet);
      const hand = Array.isArray(view.hand) ? view.hand : [];
      const card = hand.find((item) => Number(item.id) === id);
      const value = String((card && card.value) || "").toLowerCase();
      if (value === "wild" || value === "wild4") {
        state.gameCvetColorCard = { id: id };
        renderGameTable();
        return;
      }
      performGameAct({ card: id });
      return;
    }
    if (target.dataset.gcolor) {
      const pending = state.gameCvetColorCard;
      if (!pending) {
        return;
      }
      performGameAct({ card: Number(pending.id), color: target.dataset.gcolor });
      return;
    }
    if (target.dataset.gtrump) {
      performGameAct({ trump: target.dataset.gtrump });
      return;
    }
    if (target.dataset.gkozel) {
      performGameAct({ card: target.dataset.gkozel });
    }
  }

  function onGamesAction(event) {
    const target = event.target.closest(
      "[data-game],[data-table],[data-act],[data-gact],[data-gpact]"
    );
    if (!target || !ui.gamesScreen || !ui.gamesScreen.contains(target)) {
      return;
    }
    if (target.dataset.game) {
      state.gameForm.gameId = target.dataset.game;
      state.gameForm.options = {};
      ensureGameForm();
      renderGamesCatalog();
      return;
    }
    if (target.dataset.table) {
      openGameTable(target.dataset.table);
      return;
    }
    const act = target.dataset.act || target.dataset.gact || target.dataset.gpact;
    if (!act) {
      return;
    }
    const view = gameStateOf(state.gameTable);
    if (act === "rules") {
      showGameRules();
    } else if (act === "mini-to-main") {
      gameMiniToMain();
    } else if (act === "create-table") {
      createGameTable(false);
    } else if (act === "quick-table") {
      createGameTable(true);
    } else if (act === "bs-rotate") {
      const placement = battleshipPlacement();
      placement.horizontal = !placement.horizontal;
      renderGameTable();
    } else if (act === "bs-clear") {
      battleshipClear();
    } else if (act === "bs-random") {
      battleshipRandom();
    } else if (act === "bs-ready") {
      const placement = battleshipPlacement();
      if (!placement.ships.length || battleshipRemaining(view).length) {
        showToast("Расставьте весь флот");
        return;
      }
      performGameAct({ ships: placement.ships });
    } else if (act === "durak-take") {
      performGameAct({ take: true });
    } else if (act === "durak-pass") {
      performGameAct({ pass: true });
    } else if (act === "durak-transfer") {
      const transfer = durakTransferInfo(gameStateOf(state.gameTable));
      if (!transfer.allowed) {
        showToast(transfer.reason || "Перевод недоступен");
        return;
      }
      state.gameTransfer = !state.gameTransfer;
      renderGameTable();
    } else if (act === "kozel-take") {
      performGameAct({ action: "take" });
    } else if (act === "cvet-draw") {
      performGameAct({ draw: true });
    } else if (act === "cvet-pass") {
      performGameAct({ pass: true });
    } else if (act === "cvet-shout") {
      performGameAct({ shout: true });
    } else if (act === "cancel-color") {
      state.gameCvetColorCard = null;
      renderGameTable();
    } else if (act === "gp-fold") {
      performGameAct({ fold: true });
    } else if (act === "gp-check") {
      performGameAct({ check: true });
    } else if (act === "gp-call") {
      performGameAct({ call: true });
    } else if (act === "gp-raise") {
      const bounds = pokerRaiseBounds(view);
      const input = pokerRaiseInput();
      let source = input ? String(input.value).trim() : "";
      if (!source) {
        source = state.gameRaise == null ? String(bounds.min) : String(state.gameRaise);
      }
      const parsed = pokerRaiseValidate(source, bounds);
      if (!parsed.ok) {
        state.gameRaiseRaw = source;
        state.gameRaiseError = parsed.error;
        pokerRaisePaint(parsed.error);
        showToast(parsed.error);
        return;
      }
      state.gameRaise = parsed.value;
      state.gameRaiseRaw = null;
      state.gameRaiseError = "";
      state.gameRaiseFocus = false;
      performGameAct({ raise: parsed.value });
    } else if (act === "gp-allin") {
      performGameAct({ allin: true });
    } else if (act === "gp-draw") {
      performGameAct({ draw: Array.isArray(state.gameDraw) ? state.gameDraw.slice() : [] });
    } else if (act === "gp-next") {
      performGameAct({ "next-hand": true });
    } else if (act === "bg-pass") {
      performGameAct({ pass: true });
    } else {
      runGameTableAct(act, target);
    }
  }

  function onGamesChange(event) {
    const target = event.target;
    if (target && target.closest) {
      const raiseField = target.closest("[data-gpraise]");
      if (raiseField) {
        pokerRaiseFromSlider(raiseField);
        return;
      }
      const raiseInput = target.closest("[data-gpraise-input]");
      if (raiseInput) {
        pokerRaiseCommit(raiseInput.value);
        return;
      }
    }
    const field = event.target.closest("[data-field]");
    if (field) {
      if (field.dataset.field === "level") {
        state.gameForm.botLevel = String(field.value);
        renderGameCreate();
        return;
      }
      const value = Number(field.value);
      if (field.dataset.field === "players") {
        state.gameForm.players = value;
      } else if (field.dataset.field === "bots") {
        state.gameForm.bots = value;
      }
      ensureGameForm();
      renderGameCreate();
      return;
    }
    const option = event.target.closest("[data-option]");
    if (option) {
      if (!state.gameForm.options) {
        state.gameForm.options = {};
      }
      state.gameForm.options[option.dataset.option] = option.value;
      renderGameCreate();
    }
  }

  // Живой ввод: ползунок и число синхронизируются в обе стороны.
  function onGamesInput(event) {
    const target = event.target;
    if (!target || !target.closest) {
      return;
    }
    const slider = target.closest("[data-gpraise]");
    if (slider) {
      pokerRaiseFromSlider(slider);
      return;
    }
    const input = target.closest("[data-gpraise-input]");
    if (input) {
      pokerRaiseFromTyping(input);
    }
  }

  function onGamesKeyDown(event) {
    const target = event.target;
    if (!target || !target.closest) {
      return;
    }
    const input = target.closest("[data-gpraise-input]");
    if (!input) {
      return;
    }
    if (event.key === "Enter") {
      event.preventDefault();
      pokerRaiseCommit(input.value);
      state.gameRaiseCaret = null;
      try {
        input.select();
      } catch (err) {
        // Выделение недоступно для input[type="number"].
      }
      return;
    }
    if (event.key === "Escape") {
      event.preventDefault();
      resetGameRaise();
      renderGameTable();
    }
  }

  function onGamesFocusIn(event) {
    const target = event.target;
    if (target && target.closest && target.closest("[data-gpraise-input]")) {
      state.gameRaiseFocus = true;
    }
  }

  function onGamesFocusOut(event) {
    const target = event.target;
    if (!target || !target.closest) {
      return;
    }
    const input = target.closest("[data-gpraise-input]");
    if (!input) {
      return;
    }
    state.gameRaiseFocus = false;
    state.gameRaiseCaret = null;
    pokerRaiseCommit(input.value);
  }

  function setupGames() {
    if (ui.gamesToggleBtn) {
      ui.gamesToggleBtn.addEventListener("click", toggleGames);
    }
    if (ui.gamesCloseBtn) {
      ui.gamesCloseBtn.addEventListener("click", closeGames);
    }
    if (ui.gamesRefreshBtn) {
      ui.gamesRefreshBtn.addEventListener("click", refreshGames);
    }
    // «В окно» в шапке зала открывает партию в отдельном окне поверх всех окон
    // (на смартфоне и в браузере — сворачивает зал в карточку мини-окна), а
    // кнопка «Развернуть» в карточке возвращает зал обратно.
    if (ui.gamesMinBtn) {
      ui.gamesMinBtn.addEventListener("click", onGamesMinClick);
    }
    gamesMinButtonLabel();
    window.addEventListener("focus", gamesMiniSync);
    if (ui.gameMiniExpand) {
      ui.gameMiniExpand.addEventListener("click", expandGames);
    }
    if (ui.gameMini) {
      ui.gameMini.addEventListener("click", (event) => {
        if (event.target.closest("#game-mini-expand")) {
          return;
        }
        expandGames();
      });
    }
    if (ui.gamesScreen) {
      ui.gamesScreen.addEventListener("click", onGamesClick);
      ui.gamesScreen.addEventListener("change", onGamesChange);
      ui.gamesScreen.addEventListener("input", onGamesInput);
      ui.gamesScreen.addEventListener("keydown", onGamesKeyDown);
      ui.gamesScreen.addEventListener("focusin", onGamesFocusIn);
      ui.gamesScreen.addEventListener("focusout", onGamesFocusOut);
    }
    if (ui.gamesRulesClose) {
      ui.gamesRulesClose.addEventListener("click", hideGameRules);
    }
    if (ui.gamesRules) {
      ui.gamesRules.addEventListener("click", (event) => {
        if (event.target === ui.gamesRules) {
          hideGameRules();
        }
      });
    }
  }

  // Программный вход: по коду комнаты или по готовому адресу (для автотестов).
  function joinByCode(code) {
    const clean = String(code || "").trim();
    if (ui.roomCodeInput) {
      ui.roomCodeInput.value = clean;
    }
    state.lastCode = clean;
    return startCall({ mode: "guest" });
  }

  function joinByAddress(ip, port) {
    const target = parseTarget(String(ip || ""), normalizePort(port, DEFAULT_PORT));
    if (!target.ip) {
      return false;
    }
    setJoinTarget(target);
    state.allowSelf = true;
    return startCall({ mode: "guest" });
  }

  // ------------------------- Экономия ресурсов (игра) ------------------------ //
  // Идея: голосовой звонок остаётся рабочим, но всё, что греет процессор и
  // рисует кадры, выключается — камера, анимации, метраж, звуковые эффекты.
  // Авто-режим включается, когда на компьютере запущена игра (её определяет
  // окно приложения через WinAPI), плюс есть ручной переключатель.
  function perfSettingsLoad() {
    try {
      const raw = window.localStorage.getItem(PERF_STORAGE_KEY);
      if (!raw) {
        return;
      }
      const saved = JSON.parse(raw);
      if (!saved || typeof saved !== "object") {
        return;
      }
      state.perf.auto = saved.auto !== false;
      state.perf.manual = Boolean(saved.manual);
    } catch (error) {
      /* localStorage может быть недоступен */
    }
  }

  function perfSettingsSave() {
    try {
      window.localStorage.setItem(
        PERF_STORAGE_KEY,
        JSON.stringify({ auto: state.perf.auto, manual: state.perf.manual })
      );
    } catch (error) {
      /* localStorage может быть недоступен */
    }
  }

  function perfRender() {
    const active = Boolean(state.perf.active);
    document.documentElement.classList.toggle("perf-throttle", active);
    if (ui.perfAutoInput) {
      ui.perfAutoInput.checked = Boolean(state.perf.auto);
    }
    if (ui.perfText) {
      ui.perfText.textContent = active
        ? "Экономия: " + (state.perf.manual ? "вручную" : state.perf.game || "игра")
        : "Экономия";
    }
    if (ui.perfBtn) {
      ui.perfBtn.classList.toggle("is-on", active);
      ui.perfBtn.setAttribute("aria-pressed", active ? "true" : "false");
      ui.perfBtn.hidden = !state.inCall && !active;
      ui.perfBtn.title = active
        ? "Режим экономии включён: камера, анимации и метраж выключены. Нажмите, чтобы вернуть обычный режим."
        : "Режим экономии: выключить камеру и анимации, чтобы не тормозила игра.";
    }
  }

  // Игру может определить только настольная сборка: сервер комнаты у гостя в
  // браузере — чужой компьютер, а на телефоне доступа к процессам нет.
  function perfCanDetect() {
    if (isNativeShell()) {
      return true;
    }
    const host = String(window.location.hostname || "");
    return host === "127.0.0.1" || host === "localhost";
  }

  async function perfDetectGame() {
    const api = desktopApi();
    if (api && typeof api.game_mode === "function") {
      try {
        const info = await api.game_mode(false);
        return info && typeof info === "object" ? info : null;
      } catch (error) {
        return null;
      }
    }
    if (!perfCanDetect()) {
      return null;
    }
    // Резерв для браузера на самом хосте: тот же ответ отдаёт локальный сервер.
    try {
      const response = await window.fetch("/api/perf/game-mode", {
        cache: "no-store",
      });
      if (!response.ok) {
        return null;
      }
      const info = await response.json();
      return info && typeof info === "object" ? info : null;
    } catch (error) {
      return null;
    }
  }

  // Снижение параметров своего видео: 150 кбит/с, 5 кадров и уменьшенный кадр.
  function perfApplyVideoParams(peer, low) {
    if (!peer || !peer.pc) {
      return;
    }
    if (!low) {
      applyScreenEncoding(peer);
      return;
    }
    const sender = findSender(peer, "video");
    if (!sender || !sender.track || typeof sender.getParameters !== "function") {
      return;
    }
    try {
      const params = sender.getParameters();
      if (!params.encodings || !params.encodings.length) {
        params.encodings = [{}];
      }
      const encoding = params.encodings[0];
      encoding.maxBitrate = PERF_VIDEO_BITRATE;
      encoding.maxFramerate = PERF_VIDEO_FPS;
      encoding.scaleResolutionDownBy = PERF_VIDEO_SCALE;
      params.degradationPreference = "maintain-framerate";
      const applied = sender.setParameters(params);
      if (applied && typeof applied.catch === "function") {
        applied.catch(() => {});
      }
    } catch (error) {
      /* браузер может не поддержать параметры */
    }
  }

  function perfApplyEncoding(low) {
    peerList().forEach((peer) => perfApplyVideoParams(peer, low));
  }

  function perfSendState() {
    sendSignal({ type: "perf", level: state.perf.active ? "low" : "normal" });
  }

  function onPerfMessage(message) {
    const peer = state.peers.get(String((message && message.from) || ""));
    if (!peer) {
      return;
    }
    // Сосед экономит — снижаем качество своего видео именно к нему: голос и
    // его приём не меняются, а кодировщик почти перестаёт работать.
    perfApplyVideoParams(peer, String(message.level || "") === "low");
  }

  // Камера отпускается полностью: трек останавливается, собеседники видят
  // аватар, а не «замёрзший» кадр.
  function perfDropCamera() {
    const videoTrack = state.localStream
      ? state.localStream.getVideoTracks()[0] || null
      : null;
    if (!videoTrack) {
      state.camOn = false;
      return;
    }
    try {
      videoTrack.stop();
    } catch (error) {
      /* трек уже остановлен */
    }
    if (state.localStream) {
      state.localStream.removeTrack(videoTrack);
    }
    state.cameraTrack = null;
    state.camOn = false;
    attachOutgoingTrack("video", null).catch(() => {});
    updateLocalCard();
    sendMediaState();
  }
  // Полная остановка «рисующих» подсистем: опрос индикаторов активности и
  // полноэкранный canvas фейерверка. Всё это возвращается само при выключении.
  function perfStopEffects() {
    stopMeterLoop();
    if (ui.fxCanvas) {
      ui.fxCanvas.classList.remove("is-active");
      try {
        const ctx =
          typeof ui.fxCanvas.getContext === "function"
            ? ui.fxCanvas.getContext("2d")
            : null;
        if (ctx) {
          ctx.setTransform(1, 0, 0, 1, 0, 0);
          ctx.clearRect(0, 0, ui.fxCanvas.width, ui.fxCanvas.height);
        }
      } catch (error) {
        /* canvas уже освобождён */
      }
    }
  }

  function perfResumeMeters() {
    if (state.inCall && state.analysers.size && !state.meterTimer) {
      startMeterLoop();
    }
  }

  async function applyPerfMode(game) {
    const name = String(game || "").trim();
    if (state.perf.active) {
      if (name) {
        state.perf.game = name;
        perfRender();
      }
      return;
    }
    state.perf.active = true;
    state.perf.reason = name ? "game" : "manual";
    state.perf.game = name;
    // Запоминаем шумодав: после игры вернём умный, если он был включён.
    if (!state.perf.noiseBefore) {
      state.perf.noiseBefore = state.noiseMode;
    }
    perfStopEffects();
    perfDropCamera();
    perfApplyEncoding(true);
    if (state.noiseMode === "smart") {
      // RNNoise считает нейросеть на каждом кадре — на время игры хватает
      // базового шумодава WebAudio.
      setNoiseMode("basic", { silent: true }).catch(() => {});
    }
    destroyCinemaHls();
    perfSendState();
    perfRender();
    startPerfPoll();
  }

  function resetPerfMode(options) {
    const opts = options || {};
    if (!state.perf.active) {
      state.perf.manual = false;
      perfRender();
      return;
    }
    state.perf.active = false;
    state.perf.game = "";
    state.perf.reason = "";
    perfApplyEncoding(false);
    perfResumeMeters();
    const previousNoise = state.perf.noiseBefore;
    state.perf.noiseBefore = "";
    if (previousNoise === "smart" && state.noiseMode !== "smart") {
      setNoiseMode("smart", { silent: true }).catch(() => {});
    }
    perfSendState();
    perfRender();
    if (!opts.keepPoll) {
      stopPerfPoll();
    }
    if (!opts.silent && !state.perf.manual) {
      showToast("Обычный режим: камера и эффекты снова доступны");
    }
  }

  function stopPerfPoll() {
    if (state.perf.timer) {
      window.clearInterval(state.perf.timer);
      state.perf.timer = 0;
    }
  }

  // Один опрос: спрашиваем окно приложения (или локальный сервер) об игре.
  async function perfTick() {
    if (!state.perf.auto || !perfCanDetect()) {
      return;
    }
    const info = await perfDetectGame();
    if (!info) {
      return;
    }
    const playing = Boolean(info.active);
    const game = String(info.game || info.title || "").trim();
    if (playing && !state.perf.active) {
      await applyPerfMode(game || "игра");
    } else if (!playing && state.perf.active && !state.perf.manual) {
      resetPerfMode({ silent: true });
    } else if (playing && state.perf.active) {
      if (game && game !== state.perf.game) {
        state.perf.game = game;
        perfRender();
      }
    }
  }

  function startPerfPoll() {
    if (state.perf.timer || !state.perf.auto || !perfCanDetect()) {
      return;
    }
    state.perf.timer = window.setInterval(() => {
      perfTick().catch(() => {});
    }, PERF_POLL_INTERVAL);
  }

  // Ручное включение: работает и без игры, и на компьютере без авто-режима.
  function togglePerfMode() {
    if (state.perf.active) {
      state.perf.manual = false;
      resetPerfMode({ silent: true });
      perfSettingsSave();
      showToast("Режим экономии выключен");
      return;
    }
    state.perf.manual = true;
    applyPerfMode("").catch(() => {});
    perfSettingsSave();
    showToast("Режим экономии: камера, анимации и метраж выключены");
  }

  function setPerfAuto(enabled) {
    const value = Boolean(enabled);
    if (value === state.perf.auto) {
      perfRender();
      return;
    }
    state.perf.auto = value;
    perfSettingsSave();
    perfRender();
    const api = desktopApi();
    if (api && typeof api.set_perf_auto === "function") {
      // Сервер запоминает выбор: при следующем запуске авто-режим уже включён.
      Promise.resolve(api.set_perf_auto(value)).catch(() => {});
    }
    if (!value) {
      stopPerfPoll();
      if (state.perf.active && !state.perf.manual) {
        resetPerfMode({ silent: true });
      }
      return;
    }
    if (state.inCall) {
      startPerfPoll();
      perfTick().catch(() => {});
    }
  }

  function setupPerf() {
    perfSettingsLoad();
    if (ui.perfBtn) {
      ui.perfBtn.addEventListener("click", togglePerfMode);
    }
    if (ui.perfAutoInput) {
      ui.perfAutoInput.checked = Boolean(state.perf.auto);
      ui.perfAutoInput.addEventListener("change", () => {
        setPerfAuto(ui.perfAutoInput.checked);
      });
    }
    perfRender();
    if (state.perf.manual) {
      applyPerfMode("").catch(() => {});
    }
  }

  // ------------------------- Почта: приглашения друзьям ---------------------- //
  // Сервер держит SMTP/IMAP на стандартной библиотеке: здесь только настройки,
  // список друзей и приём найденного приглашения. Пароль приложения наружу не
  // отдаётся (сервер сообщает лишь hasPassword), поэтому поле всегда пустое.
  const EMAIL_POLL_MS = 2500;
  const EMAIL_STATUS_TEXT = {
    off: "Почта не настроена.",
    idle: "Почта готова: поиск включается кнопкой «Искать приглашение».",
    searching: "Ищем приглашения в письмах…",
    paused: "Поиск приостановлен.",
    expired: "Поиск приостановлен (10 мин истекло).",
    error: "Ошибка почты.",
  };

  function emailApi(path, payload) {
    const options = {
      method: payload === undefined ? "GET" : "POST",
      headers: {},
    };
    if (payload !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload === null ? {} : payload);
    }
    return fetch(path, options).then(async (response) => {
      let data = {};
      try {
        data = await response.json();
      } catch (error) {
        data = {};
      }
      if (!response.ok || data.ok === false) {
        const text = data.error || data.detail || "Сервер не принял запрос";
        throw new Error(String(text));
      }
      return data;
    });
  }

  function emailSetStatus(message, isError) {
    if (ui.emailStatusText) {
      ui.emailStatusText.textContent = String(message || "");
      ui.emailStatusText.classList.toggle("is-warn", Boolean(isError));
    }
    if (ui.emailStatusPill && isError) {
      ui.emailStatusPill.textContent = t("ошибка");
      ui.emailStatusPill.classList.remove("is-on");
      ui.emailStatusPill.classList.add("is-error");
    }
  }

  function emailClock(seconds) {
    const total = Math.max(0, Math.floor(Number(seconds) || 0));
    const minutes = Math.floor(total / 60);
    return minutes + ":" + String(total % 60).padStart(2, "0");
  }

  function emailRenderFriends(friends) {
    const list = ui.emailFriendsList;
    if (!list) {
      return;
    }
    list.textContent = "";
    if (!friends.length) {
      const empty = document.createElement("p");
      empty.className = "email-empty";
      empty.textContent = t("Список пуст: принимаются письма только от друзей из списка.");
      list.appendChild(empty);
      return;
    }
    friends.forEach((friend) => {
      const row = document.createElement("div");
      row.className = "email-friend";
      const main = document.createElement("div");
      main.className = "email-friend-main";
      const name = document.createElement("span");
      name.className = "email-friend-name";
      name.textContent = String(friend.name || friend.email || "");
      const address = document.createElement("span");
      address.className = "email-friend-email";
      address.textContent = String(friend.email || "");
      main.append(name, address);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "email-friend-remove";
      remove.title = t("Убрать из списка");
      remove.setAttribute("aria-label", t("Убрать {email}", { email: String(friend.email || "") }));
      remove.textContent = "×";
      remove.addEventListener("click", () => {
        emailRemoveFriend(String(friend.email || "")).catch(() => {});
      });
      row.append(main, remove);
      list.appendChild(row);
    });
  }

  function emailSearchHomeLabel(active, failed, seconds) {
    if (active) {
      return seconds > 0
        ? t("Поиск приглашений… ({time})", { time: emailClock(seconds) })
        : t("Идёт поиск приглашений…");
    }
    if (failed) {
      return t("Ошибка проверки почты (повторить)");
    }
    return t("Искать приглашение");
  }

  function emailRenderStatus(info, configured) {
    const status = String(info.status || "off");
    const seconds = Number(info.remaining || 0);
    if (ui.emailStatusPill) {
      const labels = {
        off: "выкл.",
        idle: "готово",
        searching: "поиск",
        paused: "пауза",
        expired: "истекло",
        error: "ошибка",
      };
      ui.emailStatusPill.textContent = t(labels[status] || status);
      ui.emailStatusPill.classList.toggle(
        "is-on",
        status === "searching" || status === "idle"
      );
      ui.emailStatusPill.classList.toggle("is-error", status === "error");
    }
    if (ui.emailSearchBtn) {
      // Активна только идущая сессия: на паузе кнопка снова запускает поиск.
      const active = status === "searching";
      ui.emailSearchBtn.textContent = active
        ? t("Остановить поиск")
        : t("🔍 Искать приглашение");
      ui.emailSearchBtn.disabled = !configured;
    }
    // Кнопка на главном экране показывает состояние поиска и остаток времени.
    const searching = status === "searching";
    const failed = status === "error";
    if (ui.emailSearchHomeBtn) {
      ui.emailSearchHomeBtn.textContent = emailSearchHomeLabel(
        searching,
        failed,
        seconds
      );
      ui.emailSearchHomeBtn.classList.toggle("is-searching", searching);
      ui.emailSearchHomeBtn.classList.toggle("is-error", failed);
      if (searching) {
        ui.emailSearchHomeBtn.setAttribute("aria-busy", "true");
        ui.emailSearchHomeBtn.title = t(
          "Идёт поиск приглашений: нажмите, чтобы остановить"
        );
      } else {
        ui.emailSearchHomeBtn.removeAttribute("aria-busy");
        ui.emailSearchHomeBtn.title = configured
          ? t("Искать приглашение в письмах")
          : t("Настройки почты");
      }
    }
    // Индикатор в шапке: точка светится, пока почта ищет приглашения.
    if (ui.mailTopBtn) {
      ui.mailTopBtn.classList.toggle("is-on", configured && searching);
      ui.mailTopBtn.classList.toggle("is-error", configured && failed);
      let tip = t("Настройки почты");
      if (configured && searching) {
        tip = seconds > 0
          ? t("Почта: идёт поиск, осталось {time}", { time: emailClock(seconds) })
          : t("Почта: идёт поиск приглашений");
      } else if (configured && failed) {
        tip = t("Почта: ошибка проверки писем");
      } else if (configured) {
        tip = t("Почта: готова к поиску приглашений");
      }
      ui.mailTopBtn.title = tip;
      ui.mailTopBtn.setAttribute("aria-label", tip);
    }
    if (!ui.emailStatusText) {
      return;
    }
    let text = t(EMAIL_STATUS_TEXT[status] || "");
    if (status === "searching" && seconds > 0) {
      text = t("Ищем приглашения в письмах… осталось {time}.", {
        time: emailClock(seconds),
      });
    } else if (status === "paused" && seconds > 0) {
      text = t("Поиск на паузе, сессия истекает через {time}.", {
        time: emailClock(seconds),
      });
    }
    if (status === "error" && info.lastError) {
      text = String(info.lastError);
    }
    if (info.serverError) {
      text = String(info.serverError);
    }
    if (!configured) {
      text = t("Введите адрес почты и пароль приложения, затем нажмите «Сохранить».");
    }
    ui.emailStatusText.textContent = text;
    ui.emailStatusText.classList.toggle(
      "is-warn",
      status === "error" || Boolean(info.serverError)
    );
  }

  function emailRender(config) {
    if (config) {
      state.email.config = config;
    }
    const info = state.email.config || {};
    const configured = Boolean(info.address) && Boolean(info.hasPassword);
    if (ui.emailAddressInput && document.activeElement !== ui.emailAddressInput) {
      ui.emailAddressInput.value = String(info.address || "");
    }
    if (ui.emailPasswordInput) {
      ui.emailPasswordInput.placeholder = info.hasPassword
        ? t("Пароль сохранён — введите новый, чтобы заменить")
        : t("Пароль приложения, не пароль почты");
    }
    if (ui.emailIncomingInput) {
      ui.emailIncomingInput.checked = Boolean(info.incoming && info.incoming.enabled);
    }
    if (ui.emailAutoInput) {
      const mode = (info.incoming && info.incoming.mode) || "auto";
      ui.emailAutoInput.checked = mode !== "notify";
    }
    emailRenderFriends(info.friends || []);
    emailRenderStatus(info, configured);
  }

  async function emailLoad() {
    try {
      const info = await emailApi("/api/email/config");
      emailRender(info);
      return info;
    } catch (error) {
      emailSetStatus(t("Почта недоступна: {error}", { error: error.message }), true);
      return null;
    }
  }

  function emailIncomingPayload() {
    const current = (state.email.config && state.email.config.incoming) || {};
    const enabled = ui.emailIncomingInput
      ? Boolean(ui.emailIncomingInput.checked)
      : Boolean(current.enabled);
    const auto = ui.emailAutoInput ? Boolean(ui.emailAutoInput.checked) : current.mode !== "notify";
    return { enabled: enabled, mode: auto ? "auto" : "notify" };
  }

  async function emailSave(extra) {
    const payload = Object.assign({}, extra || {});
    const address = ui.emailAddressInput ? ui.emailAddressInput.value.trim() : "";
    if (address) {
      payload.address = address;
    }
    const secret = ui.emailPasswordInput ? ui.emailPasswordInput.value.trim() : "";
    if (secret) {
      payload.appPassword = secret;
    }
    payload.incoming = emailIncomingPayload();
    try {
      const info = await emailApi("/api/email/config", payload);
      if (ui.emailPasswordInput) {
        ui.emailPasswordInput.value = "";
      }
      emailRender(info);
      return info;
    } catch (error) {
      emailSetStatus(error.message, true);
      showToast(t("Почта: {error}", { error: error.message }));
      return null;
    }
  }

  async function emailAddFriend() {
    const name = ui.emailFriendName ? ui.emailFriendName.value.trim() : "";
    const address = ui.emailFriendEmail
      ? ui.emailFriendEmail.value.trim().toLowerCase()
      : "";
    if (!address) {
      showToast(t("Укажите адрес друга"));
      if (ui.emailFriendEmail) {
        ui.emailFriendEmail.focus();
      }
      return;
    }
    const friends = ((state.email.config && state.email.config.friends) || []).slice();
    if (friends.some((item) => String(item.email || "").toLowerCase() === address)) {
      showToast(t("Этот адрес уже в списке"));
      return;
    }
    if (friends.length >= 24) {
      showToast(t("В списке уже 24 друга"));
      return;
    }
    friends.push({ name: name || address, email: address });
    if (ui.emailFriendName) {
      ui.emailFriendName.value = "";
    }
    if (ui.emailFriendEmail) {
      ui.emailFriendEmail.value = "";
    }
    const info = await emailSave({ friends });
    if (info) {
      showToast(t("Друг добавлен: {email}", { email: address }));
    }
  }

  async function emailRemoveFriend(address) {
    const friends = ((state.email.config && state.email.config.friends) || []).filter(
      (item) => String(item.email || "").toLowerCase() !== String(address || "").toLowerCase()
    );
    const info = await emailSave({ friends });
    if (info) {
      showToast(t("Адрес убран из списка"));
    }
  }

  async function emailTest() {
    const saved = await emailSave({});
    if (!saved) {
      return;
    }
    emailSetStatus(t("Проверяем вход на серверы почты…"));
    try {
      await emailApi("/api/email/test", {});
      emailSetStatus(t("Почта работает: вход на SMTP и IMAP выполнен."));
      showToast(t("Почта: вход выполнен"));
    } catch (error) {
      emailSetStatus(error.message, true);
      showToast(t("Почта: {error}", { error: error.message }));
    }
  }

  async function emailStartSearch() {
    const info = state.email.config || {};
    // Останавливает поиск только идущая сессия. Пауза (кнопка «Остановить
    // поиск» или вход в комнату) не должна мешать запустить поиск заново:
    // иначе кнопка «Искать приглашение» молчала бы до перезапуска программы.
    if (info.status === "searching") {
      await emailStopSearch();
      return;
    }
    emailSetStatus(t("Включаем поиск приглашений…"));
    try {
      const fresh = await emailApi("/api/email/search/start", {});
      emailRender(fresh);
      showToast(t("Ищем приглашения 10 минут"));
    } catch (error) {
      emailSetStatus(error.message, true);
      showToast(t("Почта: {error}", { error: error.message }));
    }
  }

  async function emailStopSearch() {
    try {
      const info = await emailApi("/api/email/search/stop", {});
      emailRender(info);
      showToast(t("Поиск приглашений остановлен"));
    } catch (error) {
      emailSetStatus(error.message, true);
    }
  }

  // Поиск приглашений работает только на главном экране: вход в комнату
  // немедленно ставит серверный опрос на паузу, а выход продолжает сессию.
  function emailSyncRoomState(inRoom) {
    const config = state.email.config || {};
    if (!config.address || !config.hasPassword) {
      return;
    }
    const status = String(config.status || "");
    if (inRoom) {
      state.email.roomResume = status === "searching" || status === "error";
      if (state.email.roomResume) {
        emailApi("/api/email/search/stop", {})
          .then((info) => emailRender(info))
          .catch(() => {});
      }
      return;
    }
    if (!state.email.roomResume) {
      return;
    }
    state.email.roomResume = false;
    emailApi("/api/email/search/resume", {})
      .then((info) => emailRender(info))
      .catch(() => {});
  }

  function emailShowHelp() {
    if (!ui.emailHelpModal) {
      return;
    }
    ui.emailHelpModal.hidden = false;
    ui.emailHelpModal.classList.add("is-visible");
    if (ui.emailHelpCloseBtn) {
      ui.emailHelpCloseBtn.focus();
    }
  }

  function emailHideHelp() {
    if (!ui.emailHelpModal) {
      return;
    }
    ui.emailHelpModal.classList.remove("is-visible");
    ui.emailHelpModal.hidden = true;
  }

  function emailShowInvite(invite) {
    state.email.invite = invite || null;
    if (ui.emailInviteFrom) {
      const who = String(invite.fromName || invite.from || t("Друг"));
      ui.emailInviteFrom.textContent = t("{who} приглашает в комнату.", { who: who });
    }
    if (ui.emailInviteCode) {
      ui.emailInviteCode.value = String(invite.code || "");
    }
    if (ui.emailInvitePassword) {
      ui.emailInvitePassword.value = invite.password
        ? String(invite.password)
        : t("пароля нет");
    }
    if (ui.emailInviteModal) {
      ui.emailInviteModal.hidden = false;
      ui.emailInviteModal.classList.add("is-visible");
    }
    if (ui.emailInviteJoinBtn) {
      ui.emailInviteJoinBtn.focus();
    }
    playJoinSound();
  }

  function emailHideInvite() {
    state.email.invite = null;
    if (!ui.emailInviteModal) {
      return;
    }
    ui.emailInviteModal.classList.remove("is-visible");
    ui.emailInviteModal.hidden = true;
  }

  function emailJoinInvite(invite) {
    const data = invite || state.email.invite;
    if (!data || !data.code) {
      return;
    }
    // Гость вводит код и пароль в те же поля, что и обычно: дальше обычный вход.
    if (ui.joinPasswordInput) {
      ui.joinPasswordInput.value = String(data.password || "");
    }
    emailHideInvite();
    emailMarkInviteFound();
    showToast(t("Приглашение из письма: подключаемся к комнате"));
    joinByCode(String(data.code || ""));
  }

  // Приглашение получено: сервер уже остановил сессию поиска, кнопка на
  // главном экране возвращается в состояние «Искать приглашение», а после
  // выхода из комнаты поиск не возобновляется.
  function emailMarkInviteFound() {
    state.email.roomResume = false;
    const config = state.email.config || {};
    config.status = "idle";
    config.remaining = 0;
    state.email.config = config;
    emailRenderStatus(
      config,
      Boolean(config.address) && Boolean(config.hasPassword)
    );
  }

  function emailHandleInvite(invite) {
    emailMarkInviteFound();
    const info = state.email.config || {};
    const mode = (info.incoming && info.incoming.mode) || "auto";
    if (mode === "auto" && !state.inCall && !state.leaving) {
      emailJoinInvite(invite);
      return;
    }
    emailShowInvite(invite);
  }

  async function emailPollTick() {
    // Во время звонка письма не проверяем: сервер сам опрашивает ящик, а
    // приглашение дождётся выхода из комнаты и придёт следующим запросом.
    if (state.inCall) {
      return;
    }
    const config = state.email.config || {};
    if (!config.address || !config.hasPassword) {
      return;
    }
    try {
      const info = await emailApi("/api/email/incoming");
      emailRender(info);
      if (info.invite) {
        emailHandleInvite(info.invite);
      }
    } catch (error) {
      /* сеть могла пропасть: следующая попытка через 2.5 секунды */
    }
  }

  function emailPollStart() {
    if (state.email.pollTimer) {
      return;
    }
    state.email.pollTimer = window.setInterval(() => {
      emailPollTick().catch(() => {});
    }, EMAIL_POLL_MS);
  }

  // Модалка настроек почты: та же форма, что раньше жила в спойлере на главной.
  function emailShowSettings() {
    if (!ui.emailSettingsModal) {
      return;
    }
    ui.emailSettingsModal.hidden = false;
    ui.emailSettingsModal.classList.add("is-visible");
    if (ui.emailSettingsCloseX) {
      ui.emailSettingsCloseX.focus();
    }
    emailLoad().catch(() => {});
  }

  function emailHideSettings() {
    if (!ui.emailSettingsModal) {
      return;
    }
    ui.emailSettingsModal.classList.remove("is-visible");
    ui.emailSettingsModal.hidden = true;
  }

  function emailSendHint(message, isError) {
    if (!ui.emailSendHint) {
      return;
    }
    const text = String(message || "");
    ui.emailSendHint.hidden = !text;
    ui.emailSendHint.textContent = text;
    ui.emailSendHint.classList.toggle("is-warn", Boolean(isError));
  }

  function emailRenderSendList() {
    const list = ui.emailSendList;
    if (!list) {
      return;
    }
    list.textContent = "";
    const info = state.email.config || {};
    const configured = Boolean(info.address) && Boolean(info.hasPassword);
    const friends = Array.isArray(info.friends) ? info.friends : [];
    if (!state.isHost) {
      emailSendHint(t("Приглашения отправляет хост комнаты."), true);
      return;
    }
    if (!configured) {
      emailSendHint(
        t("Сначала укажите почту и пароль приложения: кнопка «Почта» в шапке."),
        true
      );
      return;
    }
    if (!friends.length) {
      emailSendHint(
        t("В списке друзей пусто: добавьте адреса в настройках почты."),
        true
      );
      return;
    }
    emailSendHint("");
    friends.forEach((friend) => {
      const row = document.createElement("div");
      row.className = "email-send-row";
      const main = document.createElement("div");
      main.className = "email-send-main";
      const name = document.createElement("span");
      name.className = "email-send-name";
      name.textContent = String(friend.name || friend.email || "");
      const address = document.createElement("span");
      address.className = "email-send-email";
      address.textContent = String(friend.email || "");
      main.append(name, address);
      const send = document.createElement("button");
      send.type = "button";
      send.className = "btn ghost tiny email-send-btn";
      send.textContent = t("Отправить");
      send.addEventListener("click", () => {
        emailSendInvite(friend, send).catch(() => {});
      });
      row.append(main, send);
      list.appendChild(row);
    });
  }

  async function emailSendInvite(friend, button) {
    const address = String((friend && friend.email) || "");
    if (!address || !button) {
      return;
    }
    button.disabled = true;
    button.classList.remove("is-done");
    button.textContent = t("Отправка…");
    try {
      let code = cachedRoomCode();
      if (!code) {
        code = await roomCode(true);
      }
      const payload = { to: address, name: String(state.name || "") };
      if (code) {
        payload.code = code;
      }
      const secret = String(state.e2eePassword || "");
      if (secret) {
        payload.password = secret;
      }
      await emailApi("/api/email/send", payload);
      button.textContent = t("Отправлено ✓");
      button.classList.add("is-done");
      emailSendHint("");
      showToast(
        t("Приглашение отправлено: {who}", {
          who: String((friend && (friend.name || friend.email)) || address),
        })
      );
    } catch (error) {
      button.disabled = false;
      button.textContent = t("Повторить");
      emailSendHint(error.message, true);
      showToast(t("Почта: {error}", { error: error.message }));
    }
  }

  async function emailShowSend() {
    if (!ui.emailSendModal) {
      return;
    }
    ui.emailSendModal.hidden = false;
    ui.emailSendModal.classList.add("is-visible");
    if (ui.emailSendList) {
      ui.emailSendList.textContent = "";
    }
    emailSendHint("");
    if (ui.emailSendCloseX) {
      ui.emailSendCloseX.focus();
    }
    if (state.isHost) {
      await emailLoad();
    }
    emailRenderSendList();
  }

  function emailHideSend() {
    if (!ui.emailSendModal) {
      return;
    }
    ui.emailSendModal.classList.remove("is-visible");
    ui.emailSendModal.hidden = true;
  }

  // Кнопка «Друзья» в нижней панели комнаты нужна только хосту: гость
  // подключился к чужой комнате и рассылать приглашения не должен.
  function syncEmailRoomButton() {
    if (!ui.emailInviteRoomBtn) {
      return;
    }
    const allowed = state.isHost === true && !state.guestView;
    ui.emailInviteRoomBtn.hidden = !allowed;
    if (allowed) {
      ui.emailInviteRoomBtn.removeAttribute("aria-hidden");
      return;
    }
    ui.emailInviteRoomBtn.setAttribute("aria-hidden", "true");
    if (ui.emailSendModal && ui.emailSendModal.classList.contains("is-visible")) {
      emailHideSend();
    }
  }

  // Esc закрывает модалку почты, даже если курсор стоит в поле ввода.
  function emailOnKeydown(event) {
    if (!event || event.key !== "Escape") {
      return;
    }
    if (ui.emailSendModal && ui.emailSendModal.classList.contains("is-visible")) {
      event.preventDefault();
      emailHideSend();
      return;
    }
    if (ui.emailSettingsModal && ui.emailSettingsModal.classList.contains("is-visible")) {
      event.preventDefault();
      emailHideSettings();
    }
  }

  function emailOpenFromHome() {
    const config = state.email.config || {};
    if (!config.address || !config.hasPassword) {
      emailShowSettings();
      emailSetStatus(t("Сначала сохраните адрес почты и пароль приложения."), true);
      if (ui.emailAddressInput) {
        ui.emailAddressInput.focus();
      }
      return;
    }
    emailStartSearch().catch(() => {});
  }

  function setupEmail() {
    if (ui.emailSaveBtn) {
      ui.emailSaveBtn.addEventListener("click", () => {
        emailSave({}).then((info) => {
          if (info) {
            showToast(t("Настройки почты сохранены"));
          }
        });
      });
    }
    if (ui.emailTestBtn) {
      ui.emailTestBtn.addEventListener("click", () => {
        emailTest().catch(() => {});
      });
    }
    if (ui.emailSearchBtn) {
      ui.emailSearchBtn.addEventListener("click", () => {
        emailStartSearch().catch(() => {});
      });
    }
    if (ui.emailSearchHomeBtn) {
      ui.emailSearchHomeBtn.addEventListener("click", emailOpenFromHome);
    }
    if (ui.mailTopBtn) {
      ui.mailTopBtn.addEventListener("click", emailShowSettings);
    }
    if (ui.emailInviteRoomBtn) {
      ui.emailInviteRoomBtn.addEventListener("click", () => {
        emailShowSend().catch(() => {});
      });
    }
    if (ui.emailSettingsCloseX) {
      ui.emailSettingsCloseX.addEventListener("click", emailHideSettings);
    }
    if (ui.emailSettingsModal) {
      ui.emailSettingsModal.addEventListener("click", (event) => {
        if (event.target === ui.emailSettingsModal) {
          emailHideSettings();
        }
      });
    }
    if (ui.emailSendCloseX) {
      ui.emailSendCloseX.addEventListener("click", emailHideSend);
    }
    if (ui.emailSendModal) {
      ui.emailSendModal.addEventListener("click", (event) => {
        if (event.target === ui.emailSendModal) {
          emailHideSend();
        }
      });
    }
    document.addEventListener("keydown", emailOnKeydown);
    if (ui.emailHelpBtn) {
      ui.emailHelpBtn.addEventListener("click", emailShowHelp);
    }
    if (ui.emailHelpCloseX) {
      ui.emailHelpCloseX.addEventListener("click", emailHideHelp);
    }
    if (ui.emailHelpCloseBtn) {
      ui.emailHelpCloseBtn.addEventListener("click", emailHideHelp);
    }
    if (ui.emailHelpModal) {
      ui.emailHelpModal.addEventListener("click", (event) => {
        if (event.target === ui.emailHelpModal) {
          emailHideHelp();
        }
      });
    }
    if (ui.emailInviteCloseBtn) {
      ui.emailInviteCloseBtn.addEventListener("click", emailHideInvite);
    }
    if (ui.emailInviteJoinBtn) {
      ui.emailInviteJoinBtn.addEventListener("click", () => emailJoinInvite(null));
    }
    if (ui.emailInviteModal) {
      ui.emailInviteModal.addEventListener("click", (event) => {
        if (event.target === ui.emailInviteModal) {
          emailHideInvite();
        }
      });
    }
    if (ui.emailFriendAddBtn) {
      ui.emailFriendAddBtn.addEventListener("click", () => {
        emailAddFriend().catch(() => {});
      });
    }
    if (ui.emailFriendName) {
      ui.emailFriendName.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          if (ui.emailFriendEmail) {
            ui.emailFriendEmail.focus();
          }
        }
      });
    }
    if (ui.emailFriendEmail) {
      ui.emailFriendEmail.addEventListener("keydown", (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          emailAddFriend().catch(() => {});
        }
      });
    }
    if (ui.emailIncomingInput) {
      ui.emailIncomingInput.addEventListener("change", () => {
        emailSave({}).catch(() => {});
      });
    }
    if (ui.emailAutoInput) {
      ui.emailAutoInput.addEventListener("change", () => {
        emailSave({}).catch(() => {});
      });
    }
    emailLoad().catch(() => {});
    // Браузерный гость не опрашивает почту хоста: кнопка «Почта» скрыта.
    if (!state.guestView) {
      emailPollStart();
    }
  }

  window.GarnyDS = {
    state,
    ui,
    rtcConfig: RTC_CONFIG,
    startCall,
    endCall,
    toggleMic,
    applyMicMute,
    toggleCam,
    switchCameraFacing,
    setNoiseMode,
    cycleNoiseMode,
    rename: sendRename,
    refreshNetwork,
    refreshVersion,
    refreshUpdateStatus,
    showUpdateModal,
    hideUpdateModal,
    installUpdate,
    maybeAutoShowUpdate,
    updateDeferredVersion,
    refreshShareInfo,
    refreshMicrophones,
    applyMicDevice,
    switchToNextMic,
    toggleScreenShare,
    applyScreenTracks,
    screenAudioReport,
    measureScreenAudioLevel,
    startScreenAudioCleaner,
    stopScreenAudioCleaner,
    screenCleanerSyncRefs,
    togglePeerMute,
    isPeerMuted,
    toggleChatPanel,
    sendChat,
    appendChatLine,
    prepareChatCrypto,
    encryptChatText,
    decryptChatText,
    moderatePeer,
    copyText,
    inviteLink,
    inviteLinks,
    inviteLinkV4,
    ipv6Link,
    ipv6Address,
    hostForUrl,
    hostFromUrl,
    wsUrlFor,
    wsSecureFor,
    renderInviteLinksUi,
    roomCode,
    decodeRoomCode,
    copyRoomCode,
    isRoomCode,
    renderRoomCode,
    showInviteModal,
    hideInviteModal,
    showBrowserWarn,
    hideBrowserWarn,
    confirmBrowserWarn,
    joinByCode,
    joinByAddress,
    applyInviteLink,
    openUpnp,
    closeUpnp,
    diagnoseUpnp,
    upnpAddress,
    updateUpnpUi,
    playJoinSound,
    toggleNotifySound,
    notifySoundEnabled,
    toggleGameSound,
    togglePerfMode,
    setPerfAuto,
    applyPerfMode,
    resetPerfMode,
    perfTick,
    perfInfo() {
      return {
        active: Boolean(state.perf.active),
        auto: Boolean(state.perf.auto),
        manual: Boolean(state.perf.manual),
        game: state.perf.game,
        reason: state.perf.reason,
        noiseMode: state.noiseMode,
        camOn: Boolean(state.camOn),
        polling: Boolean(state.perf.timer),
      };
    },
    gameSoundEnabled,
    normalizeStunUrl,
    applyIceServers,
    loadStunServers,
    checkIpStatus,
    stunServers: () => (state.stunServers || []).slice(),
    renderAddressOptions,
    shareFileFromPath: shareFileFromDisk,
    openStage,
    closeStage,
    toggleStage,
    toggleAppFullscreen,
    enterAppFullscreen,
    exitAppFullscreen,
    toggleCinema,
    openCinema,
    closeCinema,
    updateCinemaFullscreenButton,
    cinemaFitFullscreenFrame,
    startCinemaSolo,
    loadCinemaSource,
    detectCinemaSource,
    cinemaSelectAudio,
    cinemaSelectSubtitles,
    renderCinemaTracks,
    pickCinemaFile,
    toggleCinemaFullscreen,
    toggleCinemaPip,
    resolveCinemaStream,
    cinemaCatalogToggle,
    cinemaCatalogOpen,
    cinemaCatalogClose,
    cinemaCatalogSearch,
    cinemaCatalogStart,
    cinemaFavoritesToggle,
    cinemaFavoritesShow,
    cinemaFavoritesSync,
    cinemaFavoriteToggle,
    cinemaFavoritesRefresh,
    finishCinemaViewing,
    tryPlayRemote,
    cinemaEnableSound,
    cinemaSoundBlocked: () => Boolean(state.cinemaSoundBlocked),
    applyMeterLevel,
    cinemaApplyVolume,
    cinemaDuckStep,
    cinemaDuckReset,
    cinemaDuckInfo() {
      const duck = state.cinemaDuck;
      const now = Date.now();
      const voices = [];
      duck.voices.forEach((voice, key) => {
        if (now < voice.until) {
          voices.push(key);
        }
      });
      return {
        level: duck.level,
        factor: CINEMA_DUCK_FACTOR,
        active: voices.length > 0,
        voices,
        expected: cinemaExpectedVolume(),
      };
    },
    updateCinemaSeekUi,
    updateCinemaRoleUi,
    showGameRules,
    hideGameRules,
    applyLang,
    cycleLang,
    emailLoad,
    emailSave,
    emailTest,
    emailAddFriend,
    emailRemoveFriend,
    emailStartSearch,
    emailStopSearch,
    emailShowInvite,
    emailHideInvite,
    emailShowHelp,
    emailHideHelp,
    setupEmail,
    langInfo() {
      return { choice: state.lang, resolved: state.langResolved };
    },
    renderGameTable,
    celebrate,
    peers() {
      return peerList().map((peer) => ({
        id: peer.id,
        name: peer.name,
        status: peer.status,
        camOn: peer.camOn,
        micOn: peer.micOn,
        screenOn: Boolean(peer.screenOn),
        muted: isPeerMuted(peer.id),
        tracks: peer.remoteStream
          ? peer.remoteStream.getTracks().map((track) => track.kind)
          : [],
      }));
    },
    info() {
      return {
        inCall: state.inCall,
        mode: state.mode,
        peerId: state.peerId,
        name: state.name,
        noiseMode: state.noiseMode,
        denoiseError: state.denoiseError,
        micOn: state.micOn,
        camOn: state.camOn,
        screenOn: state.screenOn,
        screenAudio: Boolean(state.screenAudioTrack),
        room: state.roomAddress,
        peers: this.peers(),
      };
    },
  };

  init().catch(() => {
    showToast("Не удалось инициализировать приложение");
  });
})();

