# ForeverBots Backup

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

O script instala as dependências no ambiente virtual `.venv` e gera `dist\ForeverBotsBackup.exe`. Na primeira execução, ao salvar a configuração, o app cria `config.json` ao lado do executável.
