# ForeverBots Backup

Interface para Windows que usa o pack ForeverBots/WoWForever instalado para fazer backups e restaurações. Requer Python 3.11+, o MySQL do pack, Windows PowerShell e Robocopy.

Na raiz deste repositório, execute:

```powershell
python -m pip install -r requirements.txt
python -m app
```

Também é possível iniciar com `python app/main.py`.

Em **Pasta ForeverBots**, escolha a raiz da instalação (por exemplo, `J:\WoWForever`), que contém `repack` e `mysql`. Em **Destino (OneDrive)**, escolha a pasta sincronizada pelo OneDrive ou outro diretório. Em outro PC, basta apontar esses dois campos para os novos caminhos. A configuração fica em `config.json` na raiz do projeto, ou ao lado do `.exe` se empacotado. A seleção pelo botão **Procurar…** salva automaticamente; para edição manual ou retenção, use **Salvar** ou Enter. As ações de backup e restore também salvam as alterações válidas.

- **Verificar / parar MySQL:** no cabeçalho, use este botão para consultar o MySQL local na porta do `config\my.ini` da pasta ForeverBots indicada. O destino OneDrive pode ficar em branco. Se houver um MySQL ativo, você pode mantê-lo em execução ou confirmar o encerramento normal. Informe a senha do `root` no campo mascarado (ou deixe em branco se não houver senha); cancelar mantém o MySQL em execução. A senha não é salva. A GUI aguarda a liberação da porta e informa o resultado, sem iniciar backup nem atualizar a lista.
- **Backup:** o script do pack gera os dumps de contas, personagens e bots. A GUI copia `backups` para o destino e conserva ali até N pastas `pre-manual-*` (5 por padrão). A retenção local continua a cargo do pack. A sincronização com a nuvem é feita pelo cliente OneDrive.
  - Antes do backup, se houver um MySQL ativo em `127.0.0.1` na porta do `config\my.ini` (3307 por padrão), a GUI pergunta se deseja encerrá-lo temporariamente. **Não** mantém o MySQL em execução e tenta o backup como de costume. **Sim** pede a senha do `root` em um campo mascarado: deixe em branco se não houver senha ou cancele para interromper a operação. A senha não fica salva. Após o encerramento, a GUI aguarda a liberação da porta para que o script do pack possa iniciar o MySQL necessário para o dump. Se o encerramento falhar ou a porta continuar ocupada, o backup não é iniciado.
  - Após o encerramento, tanto no botão **Verificar / parar MySQL** quanto antes do backup, a GUI confirma a liberação pela tabela de portas TCP em escuta do Windows (IPv4 e IPv6). Assim, um timeout de conexão causado por filtragem ou firewall não é confundido com uma porta ocupada. Se a porta continuar em escuta, a mensagem informa os PIDs encontrados, que podem ser de outro processo. Se a consulta falhar, a liberação não é confirmada e o backup não é iniciado.
- **Restore:** clique em **Atualizar lista**, selecione um backup `pre-*` e confirme. Se houver cópia local, ela tem preferência; se houver apenas no destino, a GUI copia a pasta para o pack antes da restauração. O restore sobrescreve contas, personagens e bots e pode restaurar arquivos do servidor e configurações.
- **Configuração local:** se existir, `zz-9-local.conf` é salvo no backup manual em `server\worldserver.conf.d\zz-9-local.conf`; na restauração, o pack o recupera pela pasta `server\` depois das bases.

## Gerar o executável (.exe)

Com o Python 3.11 ou mais recente da série 3 instalado, abra o PowerShell na raiz do repositório e execute:

```powershell
.\Build-App.ps1
```

O script instala as dependências no ambiente virtual `.venv` e gera `dist\ForeverBotsBackup.exe`. Na primeira execução, ao salvar a configuração, o app cria `config.json` ao lado do executável.
