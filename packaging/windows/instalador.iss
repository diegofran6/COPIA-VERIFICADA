; Instalador de Windows (Inno Setup). Los valores llegan desde GitHub Actions:
; iscc /DNombre="..." /DVersion="..." /DEmpresa="..." packaging\windows\instalador.iss

#ifndef Nombre
  #define Nombre "Copia Verificada"
#endif
#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef Empresa
  #define Empresa "Panda Post"
#endif

[Setup]
AppId={{7C1E5B2A-4D8F-4E3B-9A61-2F0C8D3E5B71}
AppName={#Nombre}
AppVersion={#Version}
AppPublisher={#Empresa}
DefaultDirName={autopf}\{#Nombre}
DefaultGroupName={#Nombre}
DisableProgramGroupPage=yes
OutputDir=..\..\dist
OutputBaseFilename={#Nombre} {#Version} Windows
SetupIconFile=..\..\assets\icono.ico
UninstallDisplayIcon={app}\CopiaVerificada.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequiredOverridesAllowed=dialog
WizardStyle=modern

[Languages]
Name: "es"; MessagesFile: "compiler:Languages\Spanish.isl"

[Tasks]
Name: "escritorio"; Description: "Crear un acceso directo en el escritorio"; Flags: unchecked

[Files]
Source: "..\..\dist\CopiaVerificada\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#Nombre}"; Filename: "{app}\CopiaVerificada.exe"
Name: "{autodesktop}\{#Nombre}"; Filename: "{app}\CopiaVerificada.exe"; Tasks: escritorio

[Run]
Filename: "{app}\CopiaVerificada.exe"; Description: "Abrir {#Nombre}"; Flags: nowait postinstall skipifsilent
