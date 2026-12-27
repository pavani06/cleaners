# cleaners

[English](README.md) · Português

Manutenção automática de repositórios. Cada **cleaner** procura um tipo de problema, começa só anotando o que faria e ganha autonomia aos poucos, em um repositório de cada vez.

Este projeto tem duas partes:

- **a fábrica**, que cria um cleaner novo e testa se ele acerta;
- **o motor**, que roda os cleaners em um repositório seu.

**O que já funciona:** cleaners feitos só de código, no nível `shadow`: eles leem o repositório, anotam o que relatariam e não escrevem nada nele. **O que ainda não existe:** cleaners que usam um modelo de IA, abertura de issues ou PRs por um cleaner, merge e agendamento.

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

## O que protege o seu repositório

- O detector roda em uma cópia temporária, sem os arquivos de `never_read` e sem links simbólicos.
- Das variáveis de ambiente da sua sessão, ele recebe só o `PATH`, a lista de pastas dos programas, e duas configurações fixas do Python (`PYTHONUTF8` e `PYTHONDONTWRITEBYTECODE`), que não guardam nada seu. As outras, onde costumam ficar senhas e tokens, não são repassadas.
- Se ele quebra ou demora mais de cinco minutos, a rodada é registrada como falha, nunca como "nada a fazer". O mesmo vale para um arquivo salvo no git com quebra de linha no nome, que o detector não consegue receber.

Isso evita acidentes, mas não é uma prisão: um detector é um programa comum, com o mesmo acesso que você tem ao computador. Leia o código de um cleaner de outra pessoa antes de rodá-lo.

## O que esperamos dele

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
