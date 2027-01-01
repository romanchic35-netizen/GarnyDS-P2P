; Установщик GarnyDS в оформлении приложения.
;
; Компиляция: powershell -ExecutionPolicy Bypass -File tools\build_installer.ps1
; Результат:   dist\GarnyDS-<версия>-setup.exe
;
; Версию передаёт скрипт сборки (/DAppVersion=4.5.7) — она берётся из
; APP_VERSION в app/main.py, чтобы установщик и сборка не разъезжались.
; Оформление: палитра логотипа (тёмно-синий + бирюза) и медвежонок из
; app/bear_ico.png; картинки рисует tools/make_installer_assets.py.

#ifndef AppVersion
  #define AppVersion "4.5.10"
#endif

#define AppName "GarnyDS"
#define AppExe "GarnyDS.exe"
; Сборка PyInstaller в режиме onedir: в dist\GarnyDS лежат GarnyDS.exe и папка
; _internal (интерпретатор, DLL, статика). Установщик копирует эту папку целиком.
#define AppDir "GarnyDS"
#define AppPublisher "GarnyDS"

[Setup]
; AppId фиксирован: по нему Windows узнаёт прежнюю установку при обновлении.
AppId={{5B0F7B4E-3C43-4C4E-9C2C-9A1B7B6F5D31}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#AppVersion}
VersionInfoCompany={#AppPublisher}
VersionInfoDescription=Установщик {#AppName} {#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoProductVersion={#AppVersion}
VersionInfoCopyright=MIT License
DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
AllowNoIcons=yes
; Виртуальная LAN, служба WireGuard и правила брандмауэра требуют прав
; администратора — поэтому установщик и сама программа запускаются с UAC.
#ifndef LowPriv
; Релизная сборка: установка в Program Files с правами администратора.
PrivilegesRequired=admin
#else
; Предпросмотр оформления: ставится в профиль пользователя без UAC, чтобы
; мастер можно было открыть и посмотреть, не подтверждая запрос UAC.
PrivilegesRequired=lowest
#endif
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
OutputDir=..\dist
#ifndef LowPriv
OutputBaseFilename=GarnyDS-{#AppVersion}-setup
#else
OutputBaseFilename=GarnyDS-{#AppVersion}-setup-preview
#endif
SetupIconFile=..\app\static\icon.ico
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName} {#AppVersion}
; --- Оформление в палитре логотипа -------------------------------------------
; modern dynamic  — оформление как у приложения, светлая/тёмная тема Windows
;                   выбирается при старте (в тёмной теме мастер тёмный).
; windows11       — светлый двойник встроенного тёмного стиля, чтобы светлая
;                   тема тоже была оформлена, а не системная серая.
; hidebevels      — без горизонтальных линеек между панелями.
WizardStyle=modern dynamic windows11 hidebevels
; Фон страниц мастера: светлый и тёмный варианты в палитре приложения
; (1193x864, пропорция 497:360, как рекомендует Inno Setup).
WizardBackImageFile=installer\back-light.png
WizardBackImageFileDynamicDark=installer\back-dark.png
WizardBackColor=#f4fbfc
WizardBackColorDynamicDark=#081734
; Крупная картинка слева и маленькая в заголовке страниц — медвежонок.
WizardImageFile=installer\wizard-large.png
WizardSmallImageFile=installer\wizard-small.png
LicenseFile=..\LICENSE
Compression=lzma2/max
SolidCompression=yes
CloseApplications=yes
RestartApplications=no
; Один экземпляр GarnyDS держит именованный мьютекс — установщик попросит
; закрыть запущенную программу, а не «перезапишет файл на ходу».
AppMutex=Global\GarnyDS_SingleInstance_Mutex,Local\GarnyDS_SingleInstance_Mutex
SetupMutex=Global\GarnyDS_Setup_Mutex,Local\GarnyDS_Setup_Mutex
DisableWelcomePage=no
DisableReadyPage=no
ShowLanguageDialog=auto

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; onedir-сборка: exe, папка _internal и всё остальное из dist\GarnyDS.
Source: "..\dist\{#AppDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\README.md"; DestDir: "{app}"; Flags: ignoreversion
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; onedir: перед копированием убираем прошлую папку _internal. Inno Setup только
; перезаписывает файлы, поэтому без этого при обновлении в _internal остались бы
; модули и DLL прежней версии.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{cm:UninstallProgram,{#AppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Run]
; GarnyDS.exe собран с --uac-admin, то есть с манифестом requireAdministrator.
; Записи [Run] с флагом postinstall по умолчанию запускаются с правами
; исходного пользователя без повышения (runasoriginaluser), и CreateProcess
; падал с ошибкой 740 «Запрошенная операция требует повышения» — галочка
; «Запустить GarnyDS» на последней странице мастера не работала. Флаг
; shellexec запускает программу через оболочку: она сама показывает запрос UAC
; по манифесту и стартует GarnyDS с нужными правами. Флаг nowait не нужен:
; при shellexec установщик программу не ждёт.
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: shellexec postinstall skipifsilent
; Автообновление запускает установщик с /SILENT (окно мастера не появляется),
; поэтому после тихой установки программу запускаем этой записью. shellexec
; нужен по той же причине: манифест GarnyDS требует прав администратора.
Filename: "{app}\{#AppExe}"; Flags: shellexec; Check: WizardSilent

[Registry]
Root: HKLM; Subkey: "SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{#AppExe}"; ValueType: string; ValueName: ""; ValueData: "{app}\{#AppExe}"; Flags: uninsdeletekey

[Code]
{ GarnyDS показывает интерфейс через Microsoft Edge WebView2. В Windows 11 и
  свежих Windows 10 он уже стоит; на старых сборках предупреждаем сразу, чтобы
  пользователь не искал причину пустого окна. }

const
  WebView2Key = 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';

function WebView2Version(): String;
var
  value: String;
begin
  Result := '';
  if RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', value) then
    Result := value
  else if RegQueryStringValue(HKLM, WebView2Key, 'pv', value) then
    Result := value
  else if RegQueryStringValue(HKCU, WebView2Key, 'pv', value) then
    Result := value;
end;

procedure InitializeWizard();
begin
  { Первая страница — с описанием того, что программа действительно делает
    (см. README.md), а не стандартный текст установщика. }
  WizardForm.WelcomeLabel1.Caption := '{#AppName} {#AppVersion}';
  WizardForm.WelcomeLabel2.Caption :=
    'Групповой голосовой и видеочат через локальную или виртуальную сеть: до 8 участников, демонстрация экрана, чат с передачей файлов, совместный кинозал и настольные мини-игры.' + #13#10#13#10 +
    'Аккаунты и облачные серверы не нужны: комната работает на компьютере её создателя, участники соединяются напрямую.' + #13#10#13#10 +
    'Мастер установит программу и создаст ярлыки в меню «Пуск» и на рабочем столе.';

  if WebView2Version() = '' then
    MsgBox('На компьютере не найден компонент Microsoft Edge WebView2.' + #13#10 +
           'GarnyDS показывает интерфейс через него: без WebView2 окно останется пустым.' + #13#10#13#10 +
           'Установите «Evergreen WebView2 Runtime» с сайта Microsoft и запустите GarnyDS снова.',
           mbInformation, MB_OK);
end;
