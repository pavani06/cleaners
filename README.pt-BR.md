# cleaners

[English](README.md) · Português

Manutenção automática de repositórios. Cada **cleaner** procura um tipo de problema, começa só anotando o que faria e ganha autonomia aos poucos, em um repositório de cada vez.

Este projeto tem duas partes:

- **a fábrica**, que cria um cleaner novo e testa se ele acerta;
- **o motor**, que roda os cleaners em um repositório seu.

Cleaners feitos só de código rodam em `shadow` (anotações locais) ou `report` (issues no GitHub). Nenhum dos dois altera a pasta do repositório verificado. Os cleaners ainda não usam modelos de IA, enviam resumos, abrem PRs de correção, fazem merge ou rodam por agendamento. Uma rodada agendada só pode ser [ensaiada](#ensaiar-uma-rodada-agendada).

Você precisa de Python 3.11 ou mais novo e de git. Não há nada para instalar.

## Rodar o cleaner de exemplo

O `docs-refs` acha links quebrados na documentação.

1. Na pasta deste projeto, rode o comando abaixo. Troque `../your-repo` pelo caminho do repositório que você quer configurar.

   ```sh
   python3 cleaner.py init ../your-repo
   ```

   O comando usa os nomes dos arquivos acompanhados pelo Git para identificar linguagens, documentação e possíveis verificadores. Se houver Markdown disponível, ele sugere o `docs-refs` em `shadow`. Escolha quais provedores poderão ler o projeto (`claude`, `codex` ou `both` para ambos). Enter cancela. O comando valida e cria `.cleaners.toml` na raiz, sem substituir um arquivo existente, fazer commit ou acessar a rede. A criação local requer um sistema com suporte à criação de arquivos relativa a um diretório aberto, como Linux ou macOS.

   Revise as exclusões antes de rodar. Elas cobrem nomes comuns, como `.env*`, `*.pem` e pastas `secrets`, e podem deixar de fora dados sensíveis com outros nomes. Se preferir criar o arquivo à mão, este é um exemplo mínimo com Claude:

   ```toml
   [privacy]
   providers = ["claude"]
   never_read = [".env*"]

   [cleaners.docs-refs]
   enabled = true
   level = "shadow"
   ```

   `never_read` lista os arquivos cujo conteúdo nenhum cleaner recebe; o nome deles ainda chega, na lista de arquivos do repositório. Cada item é um nome de arquivo ou pasta, em qualquer nível, sem diferenciar maiúsculas; use `*` (qualquer trecho do nome), `**` (qualquer pasta) e `?` (uma letra). Outros símbolos de padrão são recusados. Algumas letras muito raras, como as do grego antigo e as ligaduras (`ﬁ`), só são reconhecidas se escritas como no nome do arquivo. `providers` diz quais empresas de IA podem ler o repositório; o campo é obrigatório, mas nada é enviado a elas hoje, porque os cleaners atuais são só código.

2. Na pasta deste projeto, que precisa ficar fora do repositório verificado, rode:

   ```sh
   python3 cleaner.py run ../your-repo
   ```

   Troque `../your-repo` pelo caminho do seu repositório.

O resultado aparece na tela e fica guardado aqui, em `runs/`: um arquivo de texto com os achados e uma linha em `runs/ledger.jsonl` com data, resultado, custo e se a rodada conta como prova para subir de nível. Só conta a rodada de um cleaner salvo no git, sem nada mudado ou novo nesta pasta, em um repositório com endereço remoto. O git ignora essa pasta. O motor olha só arquivos que o git do seu repositório já acompanha (`git add`).

## Propor a configuração no GitHub

Para abrir um PR de configuração no GitHub.com, disponibilize `GH_TOKEN` ou `GITHUB_TOKEN` no ambiente com acesso aos repositórios escolhidos e permissão de escrita em Contents e Pull requests. Escolha um dos comandos:

```sh
python3 cleaner.py init ../your-repo --pr
python3 cleaner.py onboard --owner pavani06
```

O primeiro usa o `origin` do projeto local. O segundo percorre os repositórios do dono indicado aos quais a conta tem acesso de escrita, pulando os arquivados ou desativados. Ambos consultam os nomes de arquivos da branch padrão no GitHub. Não enviam arquivos locais. Projetos que já têm `.cleaners.toml` ou sem Markdown disponível são pulados.

Cada projeto pede sua própria escolha de provedores. Leia a proposta e digite o nome completo `dono/repositório` para criar a branch `task/cleaners-init` e abrir um PR só com a configuração. Enter pula esse projeto. Confira as exclusões no PR antes de aprovar. Se uma etapa falhar, o lote continua e o comando retorna erro ao final. Uma branch já criada permanece para conferência e o comando não a substitui. Nenhum desses comandos faz merge, agenda ou executa cleaners.

## Publicar achados no GitHub

Depois de revisar as anotações locais, o dono pode aprovar e integrar um PR no repositório verificado que substitua a seção do cleaner em `.cleaners.toml` pelo trecho abaixo. Mantenha a seção de privacidade. Se o limite de issues estiver ausente ou for zero, o motor recusa a execução.

```toml
[cleaners.docs-refs]
enabled = true
level = "report"
outputs = { issue = 1 }
```

Use `python3 cleaner.py run ../your-repo`, com o repositório verificado na versão mais recente da branch padrão no GitHub.com. O endereço de `origin` define onde abrir a issue. Configure `GH_TOKEN` ou `GITHUB_TOKEN` no ambiente com acesso apenas a esse repositório, leitura de Contents e leitura e escrita de Issues. Nunca coloque o token no arquivo de regras.

O motor verifica os arquivos do commit e ignora edições locais. As regras locais precisam coincidir com as do commit. Sem achados, o motor não consulta o GitHub, a não ser que um cleaner declare `inputs`. Com achados, confirma a versão no GitHub e envia **todas as linhas que o detector imprimir** para uma issue. Use apenas detectores confiáveis cuja saída possa ser vista por todos com acesso às issues. Os nomes dos arquivos cobertos por `never_read` ainda chegam ao detector.

O repositório pode incluir uma nota (`issue_note`) antes dos achados e pedir uma etiqueta existente (`issue_label`) ao abrir a issue. Revise a nota como Markdown do GitHub. Para pedir a etiqueta, defina `outputs = { issue = 1, label = 1 }` e use um token de uma pessoa com acesso de escrita no repositório. Mantenha as permissões do token indicadas acima. O motor confere o acesso, o nome exato da etiqueta e se ela está ativa antes de abrir a issue e confirma a etiqueta na resposta. Veja o [exemplo de regras](schema/example.cleaners.toml).

O motor mostra o endereço da issue e reutiliza uma issue aberta com o mesmo título, os mesmos achados, a mesma nota e a etiqueta exigida, se houver. Se os mesmos achados estiverem com outra nota ou faltar a etiqueta exigida, o motor para e mostra o endereço para conferência. Se os achados mudarem, pode abrir outra. As anteriores ficam como estão. Rode uma cópia por vez para evitar duplicatas. Um relatório com mais de 65.536 caracteres fica só na máquina. Se houver recusa ou falha na entrega, o comando termina com erro. Se a resposta demorar além do limite, confira o repositório antes de repetir porque o GitHub pode já ter criado a issue.

Use uma cópia com os arquivos necessários já baixados. Se faltarem objetos do Git, a execução falha. Mesmo uma rodada que não conta para promoção pode publicar. Para voltar às anotações locais, troque o nível para `shadow` e remova `outputs`, `issue_note` e `issue_label` na mesma alteração das regras.

## Ensaiar uma rodada agendada

O `routine.py` roda um cleaner inscrito no minuto marcado, no máximo uma vez por horário. **Nada o chama por você:** este projeto não instala agendador. **Também não há destino real:** a linha de comando nunca envia nada, então uma checagem em `report` que deu certo e trouxe achados termina como `blocked`. Quando a própria checagem falhou, o horário termina como `failed`. Ele precisa de Linux. Use um repositório de treino.

O caminho inteiro, com sete dias simulados, roda sem rede contra um GitHub de mentira:

```sh
python3 -m unittest discover -s tests -p test_pilot.py -v
```

Para experimentar os comandos, salve no git o horário nas regras do repositório de treino. A hora é UTC e só vale minuto e hora fixos, todos os dias (`* * *`) ou de segunda a sexta (`* * 1-5`):

```toml
[cleaners.docs-refs]
enabled = true
level = "shadow"
schedule = "0 18 * * 1-5"
```

Inscreva com o mesmo horário e o caminho completo do repositório. A pasta de estado precisa ficar fora de todo repositório inscrito, e também este projeto e o `runs/` dele, mesmo quando for um link. O `enroll` mostra um id, que todos os outros comandos pedem:

```sh
python3 routine.py enroll ../routine-state /full/path/practice-repo docs-refs "0 18 * * 1-5"
python3 routine.py tick ../routine-state <id>
python3 routine.py status ../routine-state
```

O `tick` só roda o cleaner no minuto marcado. Em outra hora, diz que não havia nada a fazer. Ele mostra o horário, como terminou e um motivo fixo. Os achados vão para `runs/`, como em uma rodada manual. Quando algo ali já tem o nome da nova nota, ou o registro não é um arquivo comum antes da rodada, o horário termina como `blocked`, nada é enviado e o que estava lá fica como estava. Um minuto que passou sem `tick` aparece no `status` como `missed` e nunca é refeito. Uma tentativa interrompida, ou cujo relatório pode existir sem prova, segura o id: os horários seguintes terminam como `blocked` até alguém resolver.

Parar o `tick`, com Ctrl+C ou um sinal, encerra aquele processo. O próximo trabalho agendado começa em um novo, a partir do que foi salvo.

No ensaio, onde há um destino de mentira, toda resposta e todo motivo guardado dizem `simulated`.

O `value` resume quanto o cleaner valeu em um repositório, com o nome que aparece no registro:

```sh
python3 routine.py value ../routine-state <id> github.com/owner/practice-repo records.json
```

O último arquivo é seu e tem exatamente estas três listas. Os campos de cada item estão em `summarize`, no [outcomes.py](outcomes.py). O que você deixar de fora conta como desconhecido, nunca como zero:

```json
{"observations": [], "judgments": [], "minutes": []}
```

**Para pausar,** use `pause`. Uma tentativa que já começou continua. O `resume` não refaz nada.

**Para voltar atrás,** pause, resolva o que está preso e encerre o id com `retire`. Olhe o destino antes de resolver um horário: o `resolve` só o reconhece como `failed` ou `blocked` e nunca o conta como entregue. Copie o horário do `status`. Um id encerrado guarda o histórico e nunca mais roda:

```sh
python3 routine.py pause ../routine-state <id>
python3 routine.py resume ../routine-state <id>
python3 routine.py resolve ../routine-state <id> 2026-12-28T18:00:00+00:00 failed "no report at the destination"
python3 routine.py retire ../routine-state <id>
```

O que isto não promete: que algo rode sozinho, que um relatório chegue ao GitHub ou que haja tempo poupado, porque nenhuma rodada real mostrou isso. Depois de uma tentativa interrompida, `created` quer dizer que o destino tem exatamente uma issue aberta com o texto deste relatório. Não se sabe quem a abriu, então olhe o destino antes de confiar. Ele pode estar errado em três casos raros:

- O processo parou depois que o destino respondeu e antes de salvar essa resposta. Ela se perde, mesmo que citasse outra issue.
- O salvamento do relatório falhou depois da troca de nome do arquivo, depois falhou a remoção do relatório salvo e depois a resposta da própria rotina não pôde ser guardada. Nada foi enviado, e uma issue idêntica de outra pessoa é tomada por este relatório.
- O relatório foi enviado, o salvamento da resposta do destino falhou, depois falhou a remoção do relatório salvo e depois a resposta da própria rotina não pôde ser guardada. A resposta do destino se perde, mesmo que citasse outra issue.

Duas cópias de um repositório, cada uma com seu id, podem relatar o mesmo achado duas vezes. Uma rodada morta à força pode deixar uma pasta `tmp` na pasta de estado. Apague quando nada estiver rodando. Depois de um erro, leia o `status` antes de tentar de novo.

## Criar o seu cleaner

Exemplo: um cleaner que acha anotações `FIXME` esquecidas.

1. Crie o molde:

   ```sh
   python3 cleaner.py new fixme
   ```

2. Preencha a ficha, `cleaners/fixme/cleaner.toml`. Ela diz o problema e traz casos de teste: pequenos repositórios de mentira e as linhas exatas que o cleaner deve escrever para cada um. É preciso ao menos um caso com problema e um sem.

   ```toml
   problem = "A FIXME note left in a file."

   [cases.planted]
   expected = ["app.py:2: FIXME left behind"]
   [cases.planted.files]
   "app.py" = "x = 1\n# FIXME: check this\n"

   [cases.clean]
   expected = []
   [cases.clean.files]
   "app.py" = "x = 1\n"
   ```

3. Escreva o detector, `cleaners/fixme/detect.py`. Ele escreve uma linha por problema e fica calado quando não há nenhum:

   ```python
   import sys
   from pathlib import Path

   for path in sys.stdin.read().splitlines():
       if not Path(path).is_file():
           continue  # a never_read file: its name is listed, its content is not here
       lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
       for number, line in enumerate(lines, 1):
           if "FIXME" in line:
               print(f"{path}:{number}: FIXME left behind")
   ```

4. Teste. Só siga quando todos os casos derem `ok`; o `run` testa de novo a cada vez e recusa um cleaner que falha:

   ```sh
   python3 cleaner.py test fixme
   ```

5. Ligue no `.cleaners.toml` do seu repositório e rode como no exemplo acima:

   ```toml
   [cleaners.fixme]
   enabled = true
   level = "shadow"
   ```

Um cleaner também pode ler dados do GitHub. A ficha diz do que ele precisa: `inputs = ["github.pulls"]`, e os outros nomes são `github.issues`, `github.milestones` e `github.branches`. **O que o motor deve:** antes de o detector rodar, `cleaner.py run` lê essas seções no GitHub, sem mudar nada lá, com o token de `GH_TOKEN` ou `GITHUB_TOKEN`, e as deixa em `.cleaners-input/github.json` na cópia temporária, no formato `cleaners.github/1`. Uma seção que está lá está completa. Quando uma não pode ser completada, a rodada é registrada como `failed`. Quando a checagem de um cleaner assim falha, nenhuma issue é aberta, mesmo com achados. O detector nunca recebe o token, o arquivo não aparece na lista que ele recebe, e um repositório que tenha no git qualquer coisa chamada `.cleaners-input` é recusado. **O que o detector deve:** não abre a rede nem consulta o relógio, porque o "agora" é `collected_at`. Ele recusa um `schema` que não conhece e a falta de uma seção de que precisa: saída diferente de zero, com uma linha de motivo. Ignora `.cleaners-input/` na lista, onde um caso de teste o mostra. Escreve como código visível um caractere que quebraria a linha, que o nome de um branch pode ter. Um caso de teste com `refuses = true` no lugar de `expected` só passa quando o detector recusa. Uma rodada agendada ainda não coleta nada, então nela esse cleaner termina como `failed` quando todos os nomes necessários estão listados na chave abaixo.

**Quem decide é o seu repositório.** Um cleaner cuja ficha pede pelo menos um dado também precisa da chave `cleaners.<id>.inputs` no `.cleaners.toml` do repositório, na seção dele, com todos os nomes que a ficha tem: `inputs = ["github.pulls"]`. Quando falta um, nada é coletado do GitHub para o detector dele, o detector não começa e a rodada é registrada como `blocked`; os outros rodam normalmente. Listar mais do que a ficha pede não dá nada a mais. Para retirar a permissão, apague a chave.

## O que protege o seu repositório

- O detector roda em uma cópia temporária, sem os arquivos de `never_read` e sem links simbólicos.
- Das variáveis de ambiente da sua sessão, ele recebe só o `PATH`, a lista de pastas dos programas, e duas configurações fixas do Python (`PYTHONUTF8` e `PYTHONDONTWRITEBYTECODE`), que não guardam nada seu. As outras, onde costumam ficar senhas e tokens, não são repassadas.
- Se ele quebra ou demora mais de cinco minutos, a rodada é registrada como falha, nunca como "nada a fazer". O mesmo vale para um arquivo salvo no git com quebra de linha no nome, que o detector não consegue receber.

Isso evita acidentes, mas não é uma prisão: um detector é um programa comum, com o mesmo acesso que você tem ao computador. Leia o código de um cleaner de outra pessoa antes de rodá-lo.

## O que esperamos dele

O [Caminho até a autonomia](docs/vision.md) apresenta as cinco missões propostas e as evidências de avanço.

São objetivos, não a descrição do que já funciona.

1. **Menos trabalho para o dono.** Os problemas de manutenção aparecem sem o dono procurar, e cuidar dos cleaners toma menos tempo do que eles poupam. Como medir isso ainda está em aberto.
2. **Achados confiáveis.** De cada 10 achados que o dono julga, no máximo 2 são falsos. O número é um ponto de partida, não um limite validado.
3. **Nenhum dano.** Nenhum cleaner sai do que o repositório permite. Se tentar, para na hora e só volta, em um nível mais baixo, com a aprovação do dono.
4. **Autonomia com prova.** Um cleaner só sobe de nível com o próprio histórico e com a aprovação do dono.

## Para quem vai mexer neste projeto

- Formatos do `.cleaners.toml` e do registro, e os níveis de autonomia: [schema/README.md](schema/README.md)
- Testes: `python3 -m unittest discover -s tests`
- Regras para agentes: [AGENTS.md](AGENTS.md)

## Licença

[MIT](LICENSE): use, altere e distribua, mantendo o aviso de autoria.
