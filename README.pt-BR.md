# cleaners

[English](README.md) · Português

Manutenção automática de repositórios. Cada **cleaner** procura um tipo de problema, começa só anotando o que faria e ganha autonomia aos poucos, em um repositório de cada vez.

Este projeto tem duas partes:

- **a fábrica**, que cria um cleaner novo e testa se ele acerta;
- **o motor**, que roda os cleaners em um repositório seu.

Cleaners feitos só de código rodam em `shadow` (anotações locais), em `report` (issues no GitHub) ou, só pelo relógio, em `propose` ([um pull request com a correção](#deixar-um-cleaner-propor-uma-correção), em que só você faz o merge). Nenhum altera a pasta do repositório verificado. Os cleaners ainda não usam modelos de IA, enviam resumos ou fazem merge. No Linux, você pode [ensaiar](#ensaiar-uma-rodada-agendada) uma rodada agendada e deixar um cleaner rodando [por agendamento](#rodar-por-agendamento).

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

O motor verifica os arquivos do commit e ignora edições locais. As regras locais precisam coincidir com as do commit. Sem achados, uma rodada manual não consulta o GitHub, a não ser que um cleaner declare `inputs`. Com achados, confirma a versão no GitHub e envia **todas as linhas que o detector imprimir** para uma issue. Use apenas detectores confiáveis cuja saída possa ser vista por todos com acesso às issues. Os nomes dos arquivos cobertos por `never_read` ainda chegam ao detector.

O repositório pode incluir uma nota (`issue_note`) antes dos achados e pedir uma etiqueta existente (`issue_label`) ao abrir a issue. Revise a nota como Markdown do GitHub. Para pedir a etiqueta, defina `outputs = { issue = 1, label = 1 }` e use um token de uma pessoa com acesso de escrita no repositório. Mantenha as permissões do token indicadas acima. O motor confere o acesso, o nome exato da etiqueta e se ela está ativa antes de abrir a issue e confirma a etiqueta na resposta. Veja o [exemplo de regras](schema/example.cleaners.toml).

O motor mostra o endereço da issue e reutiliza uma issue aberta com o mesmo título, os mesmos achados, a mesma nota e a etiqueta exigida, se houver. Se os mesmos achados estiverem com outra nota ou faltar a etiqueta exigida, o motor para e mostra o endereço para conferência. Se os achados mudarem, pode abrir outra. As anteriores ficam como estão. Rode uma cópia por vez para evitar duplicatas. Um relatório com mais de 65.536 caracteres fica só na máquina. Se houver recusa ou falha na entrega, o comando termina com erro. Se a resposta demorar além do limite, confira o repositório antes de repetir porque o GitHub pode já ter criado a issue.

Use uma cópia com os arquivos necessários já baixados. Se faltarem objetos do Git, a execução falha. Mesmo uma rodada que não conta para promoção pode publicar. Para voltar às anotações locais, troque o nível para `shadow` e remova `outputs`, `issue_note` e `issue_label` na mesma alteração das regras.

## Ensaiar uma rodada agendada

O `routine.py` roda um cleaner inscrito no minuto marcado, no máximo uma vez por horário. No ensaio, **nada o chama por você** e **também não há destino real:** o `tick` nunca envia nada, então uma checagem em `report` que deu certo e trouxe achados termina como `blocked`. Quando a própria checagem falhou, o horário termina como `failed`. Ele precisa de Linux. Use um repositório de treino. Para rodadas que começam sozinhas e chegam ao GitHub, veja [Rodar por agendamento](#rodar-por-agendamento).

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

Inscreva com o mesmo horário e o caminho completo do repositório. A pasta de estado precisa ficar fora de todo repositório inscrito, e também este projeto e o `runs/` dele, mesmo quando for um link. O `enroll` mostra um id, que o `tick` e os comandos sobre uma inscrição pedem:

```sh
python3 routine.py enroll ../routine-state /full/path/practice-repo docs-refs "0 18 * * 1-5"
python3 routine.py tick ../routine-state <id>
python3 routine.py status ../routine-state
```

O `tick` só roda o cleaner no minuto marcado. Em outra hora, diz que não havia nada a fazer. Ele mostra o horário, como terminou e um motivo fixo. Os achados vão para `runs/`, como em uma rodada manual. Quando algo ali já tem o nome da nova nota, ou o registro não é um arquivo comum antes da rodada, o horário termina como `blocked`, nada é enviado e o que estava lá fica como estava. Um minuto que passou sem `tick` aparece no `status` como `missed` e nunca é refeito. Uma tentativa interrompida, ou cujo relatório pode existir sem prova, segura o id: os horários seguintes terminam como `blocked` até alguém resolver.

Parar o `tick`, com Ctrl+C ou um sinal, encerra aquele processo. O próximo trabalho agendado começa em um novo, a partir do que foi salvo.

No ensaio, onde há um destino de mentira, toda resposta e todo motivo guardado dizem `simulated`.

**Para pausar,** use `pause`. Uma tentativa que já começou continua. O `resume` não refaz nada.

**Para voltar atrás,** pause, resolva o que está preso e encerre o id com `retire`. Olhe o destino antes de resolver um horário: o `resolve` só o reconhece como `failed` ou `blocked` e nunca o conta como entregue. Copie o horário do `status`. Um id encerrado guarda o histórico e nunca mais roda:

```sh
python3 routine.py pause ../routine-state <id>
python3 routine.py resume ../routine-state <id>
python3 routine.py resolve ../routine-state <id> 2026-12-28T18:00:00+00:00 failed "no report at the destination"
python3 routine.py retire ../routine-state <id>
```

O que nem o ensaio nem o relógio prometem ainda: que os relatórios cheguem ao GitHub dia após dia ou que haja tempo poupado, porque nenhuma rodada real mostrou isso. Depois de uma tentativa interrompida, ou cujo envio deu erro, `created` quer dizer que o destino tem exatamente uma issue aberta com o texto deste relatório. Não se sabe quem a abriu, então olhe o destino antes de confiar. Ele pode estar errado em quatro casos raros:

- O relatório nunca chegou, porque o envio deu erro ou o processo parou logo antes dele, e outra pessoa abriu uma issue idêntica. Essa issue é tomada por este relatório.
- O processo parou depois que o destino respondeu e antes de salvar essa resposta. Ela se perde, mesmo que citasse outra issue.
- O salvamento do relatório falhou depois da troca de nome do arquivo, depois falhou a remoção do relatório salvo e depois a resposta da própria rotina não pôde ser guardada. Nada foi enviado, e uma issue idêntica de outra pessoa é tomada por este relatório.
- O relatório foi enviado, o salvamento da resposta do destino falhou, depois falhou a remoção do relatório salvo e depois a resposta da própria rotina não pôde ser guardada. A resposta do destino se perde, mesmo que citasse outra issue.

Duas cópias de um repositório, cada uma com seu id, podem relatar o mesmo achado duas vezes. Uma rodada morta à força pode deixar uma pasta `tmp` na pasta de estado. Apague quando nada estiver rodando. Depois de um erro, leia o `status` antes de tentar de novo.

## Rodar por agendamento

O relógio roda um cleaner sozinho, no minuto que você escolher, sem nenhum agente no meio. Ele é um timer do systemd, a parte do Linux que inicia programas, e chama direto o código deste projeto. Antes de cada rodada, ele atualiza uma cópia só dele com a versão mais nova do repositório no GitHub. As pastas em que você trabalha não são tocadas. Em `report`, o que o cleaner acha vai para uma issue de verdade no GitHub, no repositório que você indicar abaixo, conforme as regras de [Publicar achados no GitHub](#publicar-achados-no-github). Em `shadow`, fica nas anotações. Em `propose`, pode virar [um pull request](#deixar-um-cleaner-propor-uma-correção).

Um cleaner em um repositório é uma **dupla**. Cada dupla tem seu id e seu timer. Nada é instalado até você dar os comandos abaixo, e eles precisam de Linux com systemd.

Em cada comando, troque todo `<...>`, com os sinais, pelo valor:

| Valor | O que é | De onde vem |
|---|---|---|
| `<home>` | A pasta do relógio, com o programa, as cópias, o token e o histórico. | Você escolhe: o caminho completo de uma pasta nova, fora de qualquer repositório. |
| `<source>` | A pasta deste projeto. | O caminho completo, que o `pwd` mostra quando você está nela. |
| `<revision>` | A versão deste projeto que você aprovou, com 40 caracteres. | `git rev-parse HEAD`, na pasta deste projeto, mostra a que está lá agora. |
| `<units>` | A pasta de units, onde o systemd procura os seus timers. | O caminho completo de `.config/systemd/user` dentro da sua pasta pessoal. |
| `<owner/repo>` | O repositório a verificar. | O endereço dele no GitHub, depois de `github.com/`. |
| `<rules-hash>` | A impressão digital do arquivo de regras que você aprovou, com 64 caracteres. | O passo 4 de Instalar mostra como descobrir. |
| `<id>` | O nome de uma dupla, com 32 caracteres. | O `clock add` mostra, e o `status` mostra de novo. |
| `<first-day>` | O primeiro dos sete dias a conferir, como `2027-01-12`, em UTC. | O primeiro dia cujo minuto marcado veio depois de você ligar os timers. |

Uma recusa é uma linha que diz o motivo. Depois de qualquer outro erro, leia o `status` antes de tentar de novo.

O que saber antes de começar:

- **O computador precisa estar acordado no minuto marcado,** com a sua sessão aberta: o systemd para os seus timers quando você sai da sessão, a não ser que o `loginctl enable-linger` esteja ligado para o seu usuário. Um minuto que passou fica como `missed` e nunca é refeito.
- **O que para as rodadas de uma dupla até alguém agir.** O `status` mostra qual foi o caso. O `pause` para a dupla até o `resume`. Se o arquivo de regras tiver qualquer byte diferente do que você aprovou, param todas as duplas daquele repositório, até você aprovar o novo (passo 4 de Instalar, uma vez para cada dupla) ou até os bytes aprovados voltarem. Se uma rodada for interrompida, ou não souber se o relatório dela existe, a dupla para até você resolver (passo 2 de Desfazer). Se alguém mudar a pasta do programa, fizer um commit na cópia do relógio ou puser outra pasta no lugar dela, as rodadas param até essa pasta voltar a ser como era. Se o registro das rodadas da dupla não puder ser lido, ou tiver algo em dobro, elas param até você desfazer a dupla e instalar de novo. Se um corretor tentou o que as regras proíbem, elas param até uma rodada com [regras em um nível mais baixo](#deixar-um-cleaner-propor-uma-correção).
- **Quando os registros do próprio relógio estão danificados.** O relógio guarda as duplas e os horários delas em um arquivo para cada versão. Um comando que não consegue ler ali o que precisa para com um erro: não envia relatório e não muda nenhum registro. Um comando que não encontra o dano ainda funciona, então o `pause` pode funcionar onde o `clock run` não funciona. Nenhum comando conserta o arquivo, e só o `proof` lê todos esses registros (veja Conferir). Quando o `proof` mostrar `a state of this home could not be read`, pare os timers desse `<home>` com a linha do `systemctl` de Desfazer (o `systemctl --user list-timers` mostra quais são), guarde a pasta, procure no GitHub um relatório que possa ter saído e instale em um `<home>` novo.
- **As rodadas do relógio são isoladas.** O detector, e do mesmo jeito um corretor, enxerga a cópia, os cleaners e os scripts deste projeto, o Python e os programas do sistema. Só escreve na cópia e fica sem rede, sem token e sem os seus outros arquivos. Isso vale só para o relógio, não para uma rodada manual, um ensaio ou o `cleaner.py test`.
- **Não mova nem copie a pasta `<home>` depois de instalar.** Os registros dela guardam caminhos completos, então um comando dado no lugar novo pode mexer no antigo.

### Instalar

1. Abra um PR no repositório com o horário no `.cleaners.toml` e faça o merge. A hora é UTC. Mantenha a seção de privacidade. Um horário de segunda a sexta (`* * 1-5`) também funciona, mas nunca completa os sete dias seguidos que a parte Conferir verifica.

   ```toml
   [cleaners.docs-refs]
   enabled = true
   level = "report"
   schedule = "0 18 * * *"
   outputs = { issue = 1 }
   ```

2. Ponha a versão aprovada deste projeto na pasta do relógio. Dê este comando na pasta deste projeto, que já precisa ter essa versão (o `git fetch` traz uma nova). Quando dá certo, ele não mostra nada:

   ```sh
   python3 routine.py clock engine <home> <source> <revision>
   ```

3. Guarde o token do GitHub. Ele só precisa de acesso aos repositórios inscritos, com leitura de Contents e leitura e escrita de Issues. Um cleaner que declara `inputs` também precisa de leitura do que ele declara. O comando fica esperando: cole o token, aperte Enter e depois Ctrl+D. Quando dá certo, ele não mostra nada. O token fica em `<home>/token`, que só o seu usuário consegue ler. Para trocá-lo, dê o comando de novo:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock token <home>
   ```

4. Instale a dupla. Primeiro descubra o hash: dê o comando abaixo com `0` no lugar de `<rules-hash>`. Ele recusa, como deve ser, e diz `the rules file is not the approved one: at commit ... its hash is ...`. Abra o `.cleaners.toml` desse commit no GitHub. Se você aprova o que está escrito lá, esse hash é o valor. Agora dê o comando com ele. O nome do cleaner e o horário que aparecem nele são os das regras do passo 1. Para outro cleaner ou outro horário, os dois mudam: aqui e nas regras.

   ```sh
   python3 <home>/engine/<revision>/routine.py clock add <home> <units> <owner/repo> docs-refs "0 18 * * *" <rules-hash>
   ```

   Ele mostra o id da dupla. Guarde. Antes de instalar, o comando testa o cleaner no isolamento e recusa se o computador não permitir isolar. Repetido com os mesmos valores, ele termina uma instalação que foi interrompida. Repetido com o hash de um novo arquivo de regras, o que está na ponta da branch padrão, ele aprova esse arquivo e mantém o id enquanto essa instalação estiver ativa. Compare o id que ele mostra com o que você guardou. Se ele mostrar um id diferente do que você guardou e você não removeu a dupla, o relógio pode ter perdido o registro daquela instalação. Pare o timer antigo com a linha do `systemctl` de Desfazer e o id que você guardou, e procure no GitHub um relatório que possa ter saído.

5. Ligue o timer. Este é um comando do sistema, e quem dá é você:

   ```sh
   systemctl --user enable --now cleaners-<id>.timer
   ```

   Depois disso, `systemctl --user list-timers` mostra a próxima rodada da dupla.

Para outra dupla, repita os passos 1, 4 e 5. O token precisa de acesso ao repositório dela também.

Depois de uma instalação, confira uma vez os registros do relógio. Dê o último comando de Conferir, o `proof`, com a data de hoje em UTC como `<first-day>`. Ele termina com código de saída 1, porque os sete dias ainda não estão completos. Procure só a linha `a state of this home could not be read`. Se ela aparecer, faça o que diz o ponto "Quando os registros do próprio relógio estão danificados", acima.

### Pausar

Para parar as rodadas de uma dupla, use `pause`. Uma rodada que já começou continua. Quando dá certo, ele não mostra nada:

```sh
python3 <home>/engine/<revision>/routine.py pause <home>/state/<revision> <id>
```

Para voltar a rodar, use `resume`. Ele também não mostra nada e não refaz nada. Um minuto que passou durante a pausa termina como `blocked`, ou como `missed` quando nenhuma rodada começou, e esse dia não conta para os sete:

```sh
python3 <home>/engine/<revision>/routine.py resume <home>/state/<revision> <id>
```

### Conferir

Para ver todas as duplas desta versão, também as removidas, use `status`. Ele mostra cada id com `paused`, `held` e os seus horários (`slots`), cada um com o jeito como terminou, o nível (`level`) que a tentativa registrou, ou por que não há nenhum, e, quando a rodada deu um, o motivo. Em `suspended` está o que suspende a dupla, ou `null`:

```sh
python3 <home>/engine/<revision>/routine.py status <home>/state/<revision>
```

Um horário terminou bem quando está como `noop` (nada a relatar), `created` (uma consulta posterior ao GitHub achou a issue deste relatório) ou `reused` (a mesma issue já estava aberta). `local_only` é um achado guardado nas anotações, de um cleaner em `shadow` ou de um em `propose` que não tinha o que propor. Em `propose`, `created` e `reused` falam de um pull request. `missed`, `blocked` e `failed` querem dizer que a checagem daquele minuto não rodou ou não chegou ao fim, ou que o relatório dela não foi enviado. `uncertain` e `interrupted` param a dupla até você resolver. Os achados ficam em `<home>/engine/<revision>/runs/`.

Para uma linha sobre o último dia que teve um horário, use `proof --daily`. Para várias duplas, escreva os ids um depois do outro, no fim:

```sh
python3 <home>/engine/<revision>/routine.py proof --daily <home> <first-day> <revision> <id>
```

A linha é assim:

```text
2027-01-13: 2 of 3 ended with nothing pending, noop 2, missed 1; 1 of 7 days complete
```

O primeiro número diz quantas duplas tiveram o dia completo, como explicado abaixo, e as palavras depois dele dizem como terminaram os horários daquele dia. O comando conta sete dias seguidos a partir de `<first-day>`. Enquanto os sete não estiverem completos, ele termina com código de saída 1, mesmo em um dia bom. Quem repassa a linha ignora esse código.

Para a prova inteira, use `proof`. Ele mostra uma linha para cada horário desses dias, ou uma para o dia que não tem nenhum, e depois quantos dias estão completos, somando todas as duplas. Só termina com código de saída 0 quando os sete dias estão completos para todas as duplas:

```sh
python3 <home>/engine/<revision>/routine.py proof <home> <first-day> <revision> <id>
```

O dia de uma dupla está completo quando tudo isto é verdade:

- Ele tem exatamente um horário, o marcado. Um horário de outra instalação do mesmo cleaner no mesmo repositório, com outro id ou outra versão, também conta, mesmo que tenha sido perdido.
- A rodada começou dentro desse minuto, com a versão que você informa e no GitHub de verdade.
- As regras tinham o nível `report` e permitiam pelo menos uma issue.
- Ela terminou sozinha como `noop`, `created` ou `reused`. Um horário que você ou o `clock settle` precisou resolver nunca completa um dia.
- O número de issues que ela pediu ao GitHub para abrir é conhecido: nenhuma em `noop` e `reused`, e em `created` pelo menos uma e no máximo as que as regras permitem. Quando o envio deu erro, esse número pode ser desconhecido, e `writes` mostra `-`.
- Todos os registros dela estão lá, uma vez cada, e nenhum contradiz outro.

Uma dupla informada duas vezes não tem dia completo. Também não tem uma dupla cujo registro de rodadas não pode ser lido, tem algo em dobro ou tem uma rodada sem horário. Quando um estado de `<home>` está assim, em qualquer versão, nenhuma dupla tem, e as duas formas acrescentam a linha `a state of this home could not be read`. Depois de um dia incompleto, recomece a contagem com um `<first-day>` posterior.

### Desfazer

Faça isto para cada dupla. Para trocar o horário ou a versão aprovada, desfaça a dupla e instale de novo: ela ganha outro id.

1. Pause:

   ```sh
   python3 <home>/engine/<revision>/routine.py pause <home>/state/<revision> <id>
   ```

2. Se o `status` mostrar `held` como `true`, resolva primeiro o horário que está preso. O comando `python3 <home>/engine/<revision>/routine.py clock settle <home> <id>` procura o relatório no GitHub e nunca envia um. Se ele mostrar `created`, está resolvido. Se não, olhe você as issues do repositório e registre o que viu, com o horário como aparece no `status`: `python3 <home>/engine/<revision>/routine.py resolve <home>/state/<revision> <id> <slot> failed "no report at the destination"`. Se nada estiver preso, siga em frente. Um horário em `propose` se resolve [de outro jeito](#deixar-um-cleaner-propor-uma-correção).

3. Desligue o timer. Este também é um comando do sistema, e quem dá é você:

   ```sh
   systemctl --user disable --now cleaners-<id>.timer
   ```

4. Remova a dupla. Espere o minuto seguinte ao da última rodada, porque naquele mesmo minuto, e enquanto uma rodada acontece, o comando recusa. Quando dá certo, ele não mostra nada:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock remove <home> <units> <id>
   ```

Os arquivos do timer e a cópia do relógio somem, com qualquer mudança que alguém tenha feito nessa cópia. Se havia outra pasta no lugar dessa cópia, ela fica onde está, e o `clock add` recusa até você tirar essa pasta dali. Há uma exceção: uma cópia que o próprio relógio fez antes, para essa dupla ou para outra, e que alguém guardou e pôs ali. O `clock add` pode usar essa cópia de novo, mesmo quando só procura o hash, e as mudanças feitas nos arquivos dela se perdem. O histórico, o programa e o token continuam em `<home>`. Quando não sobrar nenhuma dupla, revogue o token no GitHub e, antes disso, [o de propor](#deixar-um-cleaner-propor-uma-correção), se a dupla tinha um.

## Deixar um cleaner propor uma correção

Em `propose`, uma dupla do [relógio](#rodar-por-agendamento) transforma um achado em um pull request com os arquivos corrigidos, e só você faz o merge. Cada dupla tem no máximo um aberto por vez. Ela não abre issue: o que não consegue corrigir fica nas anotações. Só o relógio propõe: uma rodada manual e um ensaio recusam esse nível. O cleaner precisa de um corretor (`fix.py`) e, na ficha, de um `ceiling` igual a `propose` ou mais alto.

Para ligar, com o relógio já instalado como acima:

1. Proteja a branch padrão no GitHub. O token do passo 3 consegue escrever em qualquer branch sem proteção. O relógio nunca escreve na branch padrão, mas outra pessoa que pegasse o token poderia.

2. No `.cleaners.toml`, por um PR em que você faz o merge, diga quais arquivos o cleaner pode escrever e dê a ele o nível e um pull request por rodada. Um caminho começa na raiz do repositório. `*` e `?` ficam dentro de um nome, e um `**` inteiro vale por quaisquer pastas. O pull request diz quais dos arquivos dele estão em `protected`.

   ```toml
   [paths]
   allow = ["src/**"]
   protected = ["src/version.py"]

   [cleaners.unused-imports]
   enabled = true
   level = "propose"
   schedule = "0 18 * * *"
   outputs = { pr = 1 }
   ```

3. Guarde um segundo token, só para esta dupla. Crie um do tipo fine-grained só para este repositório, com leitura e escrita de Contents e de Pull requests, e nada mais. O GitHub acrescenta sozinho a leitura de Metadata. O comando espera como o `clock token <home>`, e o token fica em `<home>/tokens/`, que só o seu usuário consegue ler:

   ```sh
   python3 <home>/engine/<revision>/routine.py clock token <home> <owner/repo> unused-imports
   ```

4. Aprove as regras novas, como no passo 4 de Instalar. Se o relógio ainda não tinha essa dupla, ligue também o timer dela, como no passo 5 de lá.

O relógio só abre esse token quando há um achado e todas as checagens anteriores passaram. Numa rodada do relógio, nenhum detector ou corretor chega até ele. Uma dupla que volta para `report` nunca o abre, mas o arquivo fica lá até você tirar, o que também pode ser feito antes de desfazer a dupla. Depois, revogue o token no GitHub:

```sh
python3 <home>/engine/<revision>/routine.py clock token --remove <home> <owner/repo> unused-imports
```

Os casos de correção de uma ficha rodam no `cleaner.py test` e antes de cada rodada em `propose`, e só aí: nunca antes de uma rodada em `shadow` ou `report`.

**A sua resposta é o pull request.** Faça o merge para aceitar a correção. Feche sem merge para recusar: o mesmo achado nunca mais é proposto, e continua nas anotações. No `status`, `created` é um pull request novo que uma consulta posterior confirmou, `reused` é um que ainda está aberto, e `local_only` quer dizer que não havia o que propor: cada achado você já tinha recusado antes, ou o corretor deixou como estava. O motivo no `status` é curto e nunca cita os seus arquivos. O resto que a rodada conseguiu guardar está em um arquivo que termina em `.abstained.txt`, ao lado das anotações: por que um achado foi deixado como estava, o que uma checagem recusou ou o erro que parou a rodada. Quando o motivo no `status` disser que uma branch está em outro commit (`holds another commit`), apague essa branch no GitHub.

**Quando um horário está `uncertain` ou `interrupted`,** pode existir um pull request. O `clock settle` nunca resolve uma proposta. Olhe você os pull requests do repositório e resolva o horário como `failed`, mesmo quando houver um pull request lá. No lugar de `<what-you-saw>`, escreva o que encontrou, como `o pull request 12 está aberto`:

```sh
python3 <home>/engine/<revision>/routine.py resolve <home>/state/<revision> <id> <slot> failed "<what-you-saw>"
```

A próxima rodada com um achado lê todos os pull requests antes de propor de novo.

**O que suspende uma dupla.** Um corretor que cita um arquivo que as regras não o deixam escrever suspende na hora o cleaner dele naquele repositório, e nada é enviado. O mesmo acontece se o computador parar enquanto um corretor roda, ou se o programa der erro ao julgar a resposta, mesmo que o cleaner não tenha feito nada errado: aí o `status` dá a causa `undecided`. Em `suspended`, o `status` mostra a causa e o que libera a dupla.

**Como ela volta.** Faça o merge de regras que dão ao cleaner um nível mais baixo: `report` com `outputs = { issue = 1 }`, ou `shadow` sem `outputs`. Aprove essas regras com o `clock add` e deixe uma rodada acontecer com elas. Depois dessa rodada, você pode subir o nível de novo, do mesmo jeito. Nada mais libera: nem `resume`, nem instalar de novo, nem versão nova, nem o tempo. Quando a causa for `unreadable`, olhe o arquivo da dupla em `<home>/suspended/` e apague você mesmo.

O `proof` só conta dias em `report`, então um dia em `propose` nunca completa um.

## Julgar e medir

Você diz quais achados estavam certos e quantos minutos uma dupla do relógio custou e poupou. Dê estes comandos no computador do relógio, a qualquer hora, também durante uma rodada. Eles só escrevem em `<home>/value/`, e nada sai do computador. Uma dupla que você desfaz e instala de novo mantém o que você anotou. Em `<revision>`, informe uma versão instalada que tenha estes comandos: ela lê também as instalações mais antigas. Depois que você der um motivo a um julgamento, como explicado abaixo, uma versão anterior aos motivos recusa tudo o que você anotou daquela dupla, e não muda nada ali.

Para listar os achados de uma dupla, use `judge`. Cada linha tem um código, o seu veredito, com o motivo entre parênteses quando você deu um, ou `-` quando você não deu veredito, e o achado. Os que faltam julgar vêm por último:

```sh
python3 <home>/engine/<revision>/routine.py judge <home> <owner/repo> docs-refs
```

A lista mostra texto do seu repositório: deixe-a só na sua tela e não peça a um agente para rodar esse comando.

Para julgar um achado, dê o mesmo comando com `true` quando o achado está certo, ou `false` quando está errado, e depois o código dele. Para mudar de ideia, julgue de novo: vale o último veredito.

```sh
python3 <home>/engine/<revision>/routine.py judge <home> <owner/repo> docs-refs false <code>
```

Você pode acrescentar um motivo no fim desse comando, entre aspas e exatamente como está escrito aqui, como em `true <code> "right, good fix"`. Qualquer outro texto é recusado, e nada é salvo:

- `wrong detection` (detecção errada), só com `false`: não havia problema.
- `right, nothing to do` (certo, nada a fazer), só com `true`: o problema existe, e você prefere deixar como está.
- `right, wrong fix` (certo, correção errada), só com `true`: o problema existe, e a correção proposta não é a certa.
- `right, good fix` (certo, correção boa), só com `true`: o problema existe, e a correção proposta resolve.

Um julgamento novo toma o lugar do anterior inteiro: sem motivo, não sobra nenhum. O motivo é uma anotação para você: não muda nenhuma conta do resumo nem nada do que uma rodada faz. Fazer o merge de um pull request ou fechá-lo não registra nenhum julgamento, então dê o seu aqui.

Linhas idênticas nas notas contam como um achado só, mesmo quando vêm de arquivos diferentes. Quando o texto muda, é um achado novo. Mudar só o número da linha mantém o código, salvo quando o nome do arquivo ou o link impresso contém dois-pontos seguidos de espaço, como em `a: b.md`. Nesse caso o número da linha também conta, e o mesmo link em duas linhas dá dois achados. Julgue antes de apagar uma nota em `runs/`: um achado cujas notas sumiram todas sai da lista.

Para anotar minutos, use `minutes`, com ou sem achado. Cada número é o total da dupla até agora, não o que você gastou hoje, e toma o lugar do anterior, que o comando mostra. Informe todos os tipos ou só alguns:

```sh
python3 <home>/engine/<revision>/routine.py minutes <home> <owner/repo> docs-refs setup=8 triage=5 recovery=0 upkeep=2 saved=30
```

- `setup`: instalar a dupla.
- `triage`: ler e julgar os achados dela, e ler ou investigar uma correção que ela propôs.
- `recovery`: resolver um horário preso e consertar o que deu errado, como desfazer uma correção que ela propôs.
- `upkeep`: todo o resto, como aprovar regras novas.
- `saved`: o que o cleaner poupou, pela sua própria estimativa.

Um tipo que você nunca anotou fica como `unknown`. Anote como `0` um custo que você não teve.

Para o resumo da dupla, somando todas as instalações dela, use `value`:

```sh
python3 <home>/engine/<revision>/routine.py value <home> <owner/repo> docs-refs
```

Ele fica assim:

```text
findings: 4 judged, 1 false, 2 still to judge
goal 2: insufficient, 1 false in the last 4 judged, of the 10 it needs
minutes: saved 30, setup 8, triage 5, recovery 0, upkeep 2
goal 1: balance 15, saving
level report, revision 408ffd5e3a909f8c528c012474915f4e51aa2460: 10 attempts
  support: created 1, noop 6, reused 1
  apart: confirmed 1, unnamed 1
slots without an attempt: missed 1
settled by a person: 0
```

- **Os objetivos 1 e 2** (`goal 1` e `goal 2`) são os de [O que esperamos dele](#o-que-esperamos-dele). O saldo (`balance`) fica como `unknown` até os cinco tipos terem um número. O objetivo 2 fica como `insufficient` até dez achados serem julgados, e depois `met` (cumprido) ou `missed` (não cumprido). Um achado que você não julgou aparece em `still to judge` e não conta como certo nem como errado.
- **`support`** conta as rodadas que um dia podem pesar a favor de um nível mais alto. Este comando não muda nenhum nível.
- **`apart`** conta as que não podem. Em `confirmed`, a rodada foi interrompida e uma consulta posterior achou o relatório. Em `unnamed`, a issue está lá, mas nenhuma resposta do GitHub disse qual era, então outra pessoa pode ter aberto. Em `resolved`, uma pessoa disse como a rodada terminou. `uncertain` ainda não foi resolvida, ainda está rodando, ou é uma rodada em `shadow` que uma pessoa resolveu como `created` ou `reused`. `unidentifiable` não pode ser ligada a uma versão ou ao commit mais novo.

Depois de um erro, dê o mesmo comando de novo: nada conta duas vezes. Para esquecer tudo o que você anotou de uma dupla, apague o arquivo dela em `<home>/value/`.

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

Um cleaner também pode ler dados do GitHub. A ficha diz do que ele precisa: `inputs = ["github.pulls"]`, e os outros nomes são `github.issues`, `github.milestones` e `github.branches`. **O que o motor deve:** antes de o detector rodar, `cleaner.py run` ou uma rodada do relógio lê essas seções no GitHub, sem mudar nada lá, e as deixa em `.cleaners-input/github.json` na cópia temporária, no formato `cleaners.github/1`. Uma seção que está lá está completa. O token é o de `GH_TOKEN` ou `GITHUB_TOKEN` ou, em uma rodada do relógio, o que você guardou para ele. Quando uma seção não pode ser completada, a rodada é registrada como `failed`. Quando a checagem de um cleaner assim falha, nenhuma issue é aberta, mesmo com achados. O detector nunca recebe o token, o arquivo não aparece na lista que ele recebe, e um repositório que tenha no git qualquer coisa chamada `.cleaners-input` é recusado. **O que o detector deve:** não abre a rede nem consulta o relógio, porque o "agora" é `collected_at`. Ele recusa um `schema` que não conhece e a falta de uma seção de que precisa: saída diferente de zero, com uma linha de motivo. Ignora `.cleaners-input/` na lista, onde um caso de teste o mostra. Escreve como código visível um caractere que quebraria a linha, que o nome de um branch pode ter. Um caso de teste com `refuses = true` no lugar de `expected` só passa quando o detector recusa. Um ensaio não coleta nada, então nele esse cleaner termina como `failed` quando todos os nomes necessários estão listados na chave abaixo.

**Quem decide é o seu repositório.** Um cleaner cuja ficha pede pelo menos um dado também precisa da chave `cleaners.<id>.inputs` no `.cleaners.toml` do repositório, na seção dele, com todos os nomes que a ficha tem: `inputs = ["github.pulls"]`. Quando falta um, nada é coletado do GitHub para o detector dele, o detector não começa e a rodada é registrada como `blocked`; os outros rodam normalmente. Listar mais do que a ficha pede não dá nada a mais. Para retirar a permissão, apague a chave.

## O que protege o seu repositório

- O detector roda em uma cópia temporária, sem os arquivos de `never_read` e sem links simbólicos.
- Das variáveis de ambiente da sua sessão, ele recebe só o `PATH`, a lista de pastas dos programas, e duas configurações fixas do Python (`PYTHONUTF8` e `PYTHONDONTWRITEBYTECODE`), que não guardam nada seu. As outras, onde costumam ficar senhas e tokens, não são repassadas.
- Se ele quebra ou demora mais de cinco minutos, a rodada é registrada como falha, nunca como "nada a fazer". O mesmo vale para um arquivo salvo no git com quebra de linha no nome, que o detector não consegue receber.

Em uma rodada manual, em um ensaio ou no `cleaner.py test`, isso evita acidentes, mas não é uma prisão: um detector é um programa comum, com o mesmo acesso que você tem ao computador. Leia o código de um cleaner de outra pessoa antes de rodá-lo. Só as [rodadas do relógio](#rodar-por-agendamento) isolam o detector.

## O que esperamos dele

O [Caminho até a autonomia](docs/vision.md) apresenta as cinco missões propostas e as evidências de avanço.

São objetivos, não a descrição do que já funciona.

1. **Menos trabalho para o dono.** Os problemas de manutenção aparecem sem o dono procurar, e cuidar dos cleaners toma menos tempo do que eles poupam. Quem mede é você: para cada cleaner em cada repositório, você anota os minutos que ele poupou, pela sua própria estimativa, e os que ele custou em instalação, triagem, recuperação e manutenção. O saldo são os minutos poupados menos esses quatro custos, e o `value` o mostra, também quando é negativo. Até todos os tipos terem um número, o saldo é `unknown`, nunca zero. Veja [Julgar e medir](#julgar-e-medir).
2. **Achados confiáveis.** De cada 10 achados que o dono julga, no máximo 2 são falsos. O número é um ponto de partida, não um limite validado.
3. **Nenhum dano.** Nenhum cleaner sai do que o repositório permite. Se tentar, para na hora e só volta, em um nível mais baixo, com a aprovação do dono.
4. **Autonomia com prova.** Um cleaner só sobe de nível com o próprio histórico e com a aprovação do dono.

## Para quem vai mexer neste projeto

- Formatos do `.cleaners.toml` e do registro, e os níveis de autonomia: [schema/README.md](schema/README.md)
- Testes: `python3 -m unittest discover -s tests`
- Regras para agentes: [AGENTS.md](AGENTS.md)

## Licença

[MIT](LICENSE): use, altere e distribua, mantendo o aviso de autoria.
