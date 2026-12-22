# ForeverBots Backup

Interface para Windows que usa os packs ForeverCore e TortoiseBots beta instalados para fazer backups, restaurações e migração de contas e personagens. Requer Python 3.11+, o MySQL do pack, Windows PowerShell e Robocopy.

Na raiz deste repositório, execute:

```powershell
python -m pip install -r requirements.txt
python -m app
```

Também é possível iniciar com `python app/main.py`.

No cabeçalho, selecione **ForeverCore** ou **TortoiseBots beta** em **Perfil ativo**. Para cada perfil, escolha a **Pasta da instalação**, que contém `repack` e `mysql`, e o **Destino (OneDrive)**. Use pastas de destino separadas (por exemplo, `backup_forever` e `backup_tortoisebots`, lado a lado); não use a mesma pasta nem aninhe uma na outra. Só é necessário preencher o destino de um perfil para fazer backup nesse perfil. **Procurar…** salva automaticamente; para edição manual ou retenção, use **Salvar** ou Enter. Ao alternar, o app salva as alterações válidas do perfil anterior, carrega os caminhos do novo e atualiza a lista.

O `config.json` continua na raiz do projeto, ou ao lado do `.exe` se empacotado. Ele guarda `active_profile`, `profiles.forevercore` e `profiles.tortoisebots` (cada um com `root`, `backup_dest` e `keep_count`) e a posição da janela (`window_x`/`window_y`). O config antigo é carregado como ForeverCore e passa ao novo formato ao salvar, sem mover backups. Se possível, o app sugere um destino beta ao lado do destino Core e preenche a instalação beta conhecida, caso exista.

- **Verificar / parar MySQL:** no cabeçalho, use este botão para consultar o MySQL local na porta do `config\my.ini` da pasta ForeverBots indicada. O destino OneDrive pode ficar em branco. Se houver um MySQL ativo, você pode mantê-lo em execução ou confirmar o encerramento normal. Informe a senha do `root` no campo mascarado (ou deixe em branco se não houver senha); cancelar mantém o MySQL em execução. A senha não é salva. A GUI aguarda a liberação da porta e informa o resultado, sem iniciar backup nem atualizar a lista.
- **Backup:** o script do pack gera os dumps de contas, personagens e bots. O app salva `backup-info.json` com a versão do formato, a família, os dumps, a presença de configuração local e, quando disponível, os dados de build de `version.json`. O manifesto acompanha a cópia por Robocopy. A GUI conserva no destino do perfil até N pastas `pre-manual-*` (5 por padrão). A retenção local continua a cargo do pack. A sincronização com a nuvem é feita pelo cliente OneDrive.
  - Antes do backup, se houver um MySQL ativo em `127.0.0.1` na porta do `config\my.ini` (3307 por padrão), a GUI pergunta se deseja encerrá-lo temporariamente. **Não** mantém o MySQL em execução e tenta o backup como de costume. **Sim** pede a senha do `root` em um campo mascarado: deixe em branco se não houver senha ou cancele para interromper a operação. A senha não fica salva. Após o encerramento, a GUI aguarda a liberação da porta para que o script do pack possa iniciar o MySQL necessário para o dump. Se o encerramento falhar ou a porta continuar ocupada, o backup não é iniciado.
  - Após o encerramento, tanto no botão **Verificar / parar MySQL** quanto antes do backup, a GUI confirma a liberação pela tabela de portas TCP em escuta do Windows (IPv4 e IPv6). Assim, um timeout de conexão causado por filtragem ou firewall não é confundido com uma porta ocupada. Se a porta continuar em escuta, a mensagem informa os PIDs encontrados, que podem ser de outro processo. Se a consulta falhar, a liberação não é confirmada e o backup não é iniciado.
- **Restore:** a lista mostra backups dos dois perfis, com a família, a localização e os dumps presentes. Cópias locais e de OneDrive são selecionáveis separadamente. O **perfil ativo é o destino**, mesmo quando o backup foi feito no outro perfil.
  - **Restaurar completo** só fica disponível para a mesma família. O pack restaura as bases presentes, incluindo `playerbot`, além de arquivos do servidor e `version.json`, quando presentes. Para uma origem remota, o app usa uma cópia temporária completa do backup selecionado.
  - **Migrar auth + characters** é a única operação para outra família ou para origem desconhecida. Exige os dois dumps e sobrescreve contas e personagens no destino. A pasta temporária contém somente `auth.sql.gz` e `characters.sql.gz`; o script do pack não recebe `playerbot`, arquivos do servidor, configurações, versão nem manifesto. A pasta temporária é limpa no fim e o backup de origem é preservado.
  - Para backups sem manifesto, a família é inferida pela pasta local ou pelo destino exclusivo configurado. Mantenha backups legados na pasta da família que os gerou. Manifesto inválido ou incompatível com a localização deixa a origem desconhecida e impede restore completo. `version.json` não identifica a família.
- **Configuração local:** se existir, `zz-9-local.conf` é salvo no backup manual em `server\worldserver.conf.d\zz-9-local.conf`; no restore completo, o pack o recupera depois das bases.

Para conferir a UI sem mexer nos bancos, abra **Restore**, alterne o perfil ativo, selecione um backup e leia a confirmação; responda **Não**. A restauração real sobrescreve dados e não tem rollback automático.

## Gerar o executável (.exe)

Com o Python 3.11 ou mais recente da série 3 instalado, abra o PowerShell na raiz do repositório e execute:

```powershell
.\Build-App.ps1
```

O script instala as dependências no ambiente virtual `.venv` e gera `dist\ForeverBotsBackup.exe`. Na primeira execução, ao salvar a configuração, o app cria `config.json` ao lado do executável.
