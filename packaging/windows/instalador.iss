; Instalador de Windows (Inno Setup). Los valores llegan desde GitHub Actions:
; iscc /DNombre="..." /DVersion="..." /DEmpresa="..." packaging\windows\instalador.iss

#ifndef Nombre
  #define Nombre "Clonex"
#endif
#ifndef Version
  #define Version "0.0.0"
#endif
#ifndef Ejecutable
  #define Ejecutable "Clonex"
#endif
#ifndef Empresa
  #define Empresa "Panda Post"
#endif

[Setup]
AppId={{3F9A6C21-8B4E-4D7A-B5C2-91E0D4F7A6B3}
AppName={#Nombre}
AppVersion={#Version}
AppPublisher={#Empresa}
DefaultDirName={autopf}\{#Nombre}
DefaultGroupName={#Nombre}
DisableProgramGroupPage=yes
OutputDir=..\..\dist
OutputBaseFilename={#Nombre} {#Version} Windows
SetupIconFile=..\..\assets\icono.ico
UninstallDisplayIcon={app}\{#Ejecutable}.exe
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
Source: "..\..\dist\{#Ejecutable}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#Nombre}"; Filename: "{app}\{#Ejecutable}.exe"
Name: "{autodesktop}\{#Nombre}"; Filename: "{app}\{#Ejecutable}.exe"; Tasks: escritorio

[Run]
Filename: "{app}\{#Ejecutable}.exe"; Description: "Abrir {#Nombre}"; Flags: nowait postinstall skipifsilent
