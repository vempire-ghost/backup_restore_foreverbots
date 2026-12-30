# ForeverBots Backup

[English](#english) | [Português](#português)

## English

A Windows interface for creating backups, restoring data, and migrating accounts and characters using installed ForeverCore and TortoiseBots beta packs. Requires Python 3.11+, the pack's MySQL, Windows PowerShell, and Robocopy.

From the repository root, run:

```powershell
python -m pip install -r requirements.txt
python -m app
```

You can also start it with `python app/main.py`.

In the header, choose **ForeverCore** or **TortoiseBots beta** under **Active profile**. For each profile, select the **Installation folder**, which contains `repack` and `mysql`, and the **Destination (OneDrive)**. Use separate destination folders (for example, `backup_forever` and `backup_tortoisebots` as sibling folders); do not use the same folder or nest one inside the other. You only need to set the destination for the profile you want to back up. **Browse…** saves automatically; for manual edits or retention, use **Save** or press Enter. When switching profiles, the app saves valid changes to the previous profile, loads the new paths, and refreshes the list.

`config.json` is stored in the repository root, or next to the `.exe` when packaged. It stores `active_profile`, `profiles.forevercore` and `profiles.tortoisebots` (each with `root`, `backup_dest`, and `keep_count`), the language (`language`: `pt` or `en`), and window position (`window_x`/`window_y`). On first launch, the app starts in Portuguese if the system language is Portuguese; otherwise, it starts in English. You can change the language from the selector, and the choice is saved. Legacy configuration is loaded as ForeverCore and converted to the new format when saved, without moving backups. If possible, the app suggests a beta destination next to the Core destination and fills in the known beta installation path if it exists.

- **Check / stop MySQL:** checks the port from the selected installation's `config\my.ini`, even without a OneDrive destination. If the port is free or its owner cannot be verified, it only reports the result. If the owner is identified, the app shows the profile and folder and asks for confirmation before stopping **that profile's entire pack**, even if it is not the active profile. The default choice is **No**. This action never starts a backup.
- **Backup:** the pack script creates the account, character, and bot dumps. The app writes `backup-info.json` with the format version, pack family, available dumps, whether local configuration is present, and (when available) build information from `version.json`. Robocopy copies the manifest with the backup. The GUI keeps up to N `pre-manual-*` folders (5 by default) at the profile's destination. Local retention remains the pack's responsibility. OneDrive synchronization is handled by the OneDrive client.
  - The GUI checks only the active profile's port (3307 by default). It reads listening PIDs on Windows (IPv4 and IPv6), compares each executable path with `mysql\bin\mysqld.exe` under the configured roots, and verifies the protocol at `127.0.0.1` without authenticating. Inaccessible paths, mixed owners, unrecognized services, or query failures block the backup. Check the configured roots and free the port through the pack or service before trying again.
  - **Port is free:** `Backup-Now.ps1` starts the destination's MySQL. **MySQL belongs to the active profile:** the script reuses it with `--single-transaction` without stopping the game. **MySQL belongs to the other profile:** the confirmation identifies the source and destination; declining or closing cancels the backup. If accepted, the backup starts only after the owner's pack stops successfully and the port is free. A MySQL instance from another pack on a different port does not need to be stopped.
- **Stopping a pack:** for both actions, the GUI revalidates the owner and PIDs. It calls the source pack's `Stop-WoWForever.ps1` only if all detected `worldserver` and `bnetserver` processes belong to that folder and the source `my.ini` points `mysqladmin` to the confirmed local endpoint. The script tries to save characters before stopping the game and may also stop BotChat. **If it times out, the script may force-stop processes, potentially losing the last few minutes of gameplay.** The GUI confirms that the port is free using the TCP table; if that fails, it tells you to check the pack manually. It does not ask for a password or try another `mysqladmin shutdown`. Because the script lists processes globally, do not start another pack or change the configuration while stopping is in progress.
- **Restore:** the list shows the family, source, available dumps, and whether the backup includes `zz-9-local.conf`. A local copy and a OneDrive copy appear as one row with source **Both** when they have the same profile, folder name, known family, available dumps, and matching presence (or absence) of `zz-9-local.conf`. Backups that do not meet these criteria appear separately as **Local** or **OneDrive**. The **active profile is the destination**, even when the backup came from the other profile.
  - For **Both**, the app revalidates and prefers the local copy. If the local folder has been removed since the list was refreshed, the app uses the OneDrive copy only if it still passes path, family, and dump validation. If the local copy exists but fails validation, restore is stopped.
  - **Full restore** is available only for the same family. The pack restores databases present in the backup, including `playerbot`, as well as server files and `version.json` when present. For a remote source, the app creates a complete temporary copy of the selected backup.
  - **Migrate auth + characters** is the only operation available for a different or unknown source family. It requires both dumps and overwrites accounts and characters at the destination. The temporary folder contains only `auth.sql.gz`, `characters.sql.gz`, and, if present, `server\worldserver.conf.d\zz-9-local.conf`. The pack replaces that file at the destination after restoring the databases; if it is absent from the source, the destination configuration remains unchanged. Links, junctions, and special objects in the configuration path abort migration before the pack is called. No other dump (including `playerbot`), server file, `version.json`, or manifest is copied. The temporary folder is cleaned up even if migration fails, and the source backup is preserved.
  - For backups without a manifest, the family is inferred from the local folder or the exclusively configured destination. Keep legacy backups in the folder for the family that created them. An invalid manifest or one that conflicts with its location makes the source family unknown and prevents full restore. `version.json` does not identify the family.
- **Local configuration:** if present, `zz-9-local.conf` is saved in the manual backup under `server\worldserver.conf.d\zz-9-local.conf`; during a full restore, the pack restores it after the databases.

To inspect the UI without changing databases, open **Restore**, switch the active profile, select a backup, and read the confirmation; choose **No**. An actual restore overwrites data and has no automatic rollback.

## Build the executable (.exe)

With Python 3.11 or later in the 3.x series installed, open PowerShell in the repository root and run:

```powershell
.\Build-App.ps1
```

The script installs dependencies in the `.venv` virtual environment and creates `dist\ForeverBotsBackup.exe` using the project's `ForeverB.ico` icon. On first launch, saving the configuration creates `config.json` next to the executable.

## Português

Interface para Windows que usa os packs ForeverCore e TortoiseBots beta instalados para fazer backups, restaurações e migração de contas e personagens. Requer Python 3.11+, o MySQL do pack, Windows PowerShell e Robocopy.

Na raiz deste repositório, execute:

```powershell
python -m pip install -r requirements.txt
python -m app
```

Também é possível iniciar com `python app/main.py`.

No cabeçalho, selecione **ForeverCore** ou **TortoiseBots beta** em **Perfil ativo**. Para cada perfil, escolha a **Pasta da instalação**, que contém `repack` e `mysql`, e o **Destino (OneDrive)**. Use pastas de destino separadas (por exemplo, `backup_forever` e `backup_tortoisebots`, lado a lado); não use a mesma pasta nem aninhe uma na outra. Só é necessário preencher o destino de um perfil para fazer backup nesse perfil. **Procurar…** salva automaticamente; para edição manual ou retenção, use **Salvar** ou Enter. Ao alternar, o app salva as alterações válidas do perfil anterior, carrega os caminhos do novo e atualiza a lista.

O `config.json` continua na raiz do projeto, ou ao lado do `.exe` se empacotado. Ele guarda `active_profile`, `profiles.forevercore` e `profiles.tortoisebots` (cada um com `root`, `backup_dest` e `keep_count`), o idioma (`language`: `pt` ou `en`) e a posição da janela (`window_x`/`window_y`). Na primeira execução, o app inicia em Português se o idioma do sistema for português; para qualquer outro idioma, inicia em English. A escolha pode ser alterada no seletor da interface e fica salva. O config antigo é carregado como ForeverCore e passa ao novo formato ao salvar, sem mover backups. Se possível, o app sugere um destino beta ao lado do destino Core e preenche a instalação beta conhecida, caso exista.

- **Verificar / parar MySQL:** consulta a porta do `config\my.ini` da instalação exibida, mesmo sem destino OneDrive. Se a porta estiver livre ou o dono não puder ser confirmado, apenas informa. Se identificar o dono, mostra o perfil e a pasta e pede confirmação para parar **o pack inteiro daquele perfil**, mesmo que ele não seja o perfil ativo. A opção padrão é **Não**. Essa ação nunca inicia backup.
- **Backup:** o script do pack gera os dumps de contas, personagens e bots. O app salva `backup-info.json` com a versão do formato, a família, os dumps, a presença de configuração local e, quando disponível, os dados de build de `version.json`. O manifesto acompanha a cópia por Robocopy. A GUI conserva no destino do perfil até N pastas `pre-manual-*` (5 por padrão). A retenção local continua a cargo do pack. A sincronização com a nuvem é feita pelo cliente OneDrive.
  - A GUI verifica apenas a porta do perfil ativo (3307 por padrão). Lê os PIDs em escuta no Windows (IPv4 e IPv6), compara o caminho de cada executável com `mysql\bin\mysqld.exe` sob as raízes configuradas e confirma o protocolo em `127.0.0.1`, sem autenticar. Caminhos inacessíveis, donos mistos, serviços não reconhecidos ou falhas na consulta bloqueiam o backup. Confira as raízes e libere a porta pelo próprio pack ou serviço antes de tentar novamente.
  - **Porta livre:** `Backup-Now.ps1` inicia o MySQL do destino. **MySQL do próprio perfil:** o script o reutiliza com `--single-transaction`, sem parar o jogo. **MySQL do outro perfil:** a confirmação identifica origem e destino; recusar ou fechar cancela o backup. Se aceitar, o backup só começa quando a parada do dono termina com sucesso e a porta fica livre. Um MySQL de outro pack numa porta diferente não precisa ser parado.
- **Parada do pack:** para as duas ações, a GUI revalida o dono e os PIDs e só chama o `Stop-WoWForever.ps1` da origem se todos os processos `worldserver` e `bnetserver` encontrados pertencerem àquela pasta e o `my.ini` da origem apontar o `mysqladmin` para o endpoint local confirmado. O script tenta salvar os personagens antes de parar o jogo e pode parar o BotChat. **Se houver timeout, o script pode forçar a parada, com possível perda dos últimos minutos de jogo.** A GUI confirma a liberação pela tabela TCP e, se falhar, orienta a verificar o pack manualmente; não pede senha nem tenta outro `mysqladmin shutdown`. Como o script lista processos globalmente, não inicie outro pack nem altere a configuração enquanto a parada estiver em andamento.
- **Restore:** a lista mostra a família, a origem, os dumps presentes e se o backup inclui `zz-9-local.conf`. Uma cópia local e outra no OneDrive aparecem em uma única linha com origem **Ambos** quando têm o mesmo perfil, o mesmo nome de pasta, a mesma família conhecida, os mesmos dumps disponíveis e ambas incluem (ou ambas não incluem) `zz-9-local.conf`. Backups que não atendem a esses critérios aparecem separadamente, com origem **Local** ou **OneDrive**. O **perfil ativo é o destino**, mesmo quando o backup foi feito no outro perfil.
  - Para **Ambos**, o app revalida e prefere a cópia local. Se a pasta local tiver sido removida desde a atualização da lista, o app usa a cópia do OneDrive apenas se ela ainda passar pela validação de caminho, família e dumps. Se a cópia local existir mas falhar na validação, o restore é interrompido.
  - **Restaurar completo** só fica disponível para a mesma família. O pack restaura as bases presentes, incluindo `playerbot`, além de arquivos do servidor e `version.json`, quando presentes. Para uma origem remota, o app usa uma cópia temporária completa do backup selecionado.
  - **Migrar auth + characters** é a única operação para outra família ou para origem desconhecida. Exige os dois dumps e sobrescreve contas e personagens no destino. A pasta temporária contém somente `auth.sql.gz`, `characters.sql.gz` e, se presente, `server\worldserver.conf.d\zz-9-local.conf`. O pack substitui esse arquivo no destino depois das bases; se estiver ausente na origem, a configuração do destino permanece inalterada. Links, junctions e objetos especiais no caminho da configuração fazem a migração abortar antes de chamar o pack. Nenhum outro dump (inclusive `playerbot`), arquivo do servidor, `version.json` ou manifesto é copiado. A pasta temporária é limpa mesmo em caso de falha e o backup de origem é preservado.
  - Para backups sem manifesto, a família é inferida pela pasta local ou pelo destino exclusivo configurado. Mantenha backups legados na pasta da família que os gerou. Manifesto inválido ou incompatível com a localização deixa a origem desconhecida e impede restore completo. `version.json` não identifica a família.
- **Configuração local:** se existir, `zz-9-local.conf` é salvo no backup manual em `server\worldserver.conf.d\zz-9-local.conf`; no restore completo, o pack o recupera depois das bases.

Para conferir a UI sem mexer nos bancos, abra **Restore**, alterne o perfil ativo, selecione um backup e leia a confirmação; responda **Não**. A restauração real sobrescreve dados e não tem rollback automático.

## Gerar o executável (.exe)

Com o Python 3.11 ou mais recente da série 3 instalado, abra o PowerShell na raiz do repositório e execute:

```powershell
.\Build-App.ps1
```

O script instala as dependências no ambiente virtual `.venv` e gera `dist\ForeverBotsBackup.exe` usando o ícone `ForeverB.ico` do projeto. Na primeira execução, ao salvar a configuração, o app cria `config.json` ao lado do executável.
