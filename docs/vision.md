# Cleaners · Caminho até a autonomia

Um link quebrou depois que um guia mudou de pasta. Hoje, o dono pode ter de localizar
o novo destino, revisar a troca e conferir se o link voltou a funcionar. Queremos que
um cleaner que já demonstrou competência nesse repositório possa cuidar do caso
inequívoco e pedir ajuda quando houver dois destinos plausíveis.

O ganho é o [tempo poupado com manutenção confiável](../README.pt-BR.md#o-que-esperamos-dele).
Se revisar alertas e desfazer correções custar mais do que corrigir os links à mão,
aumentar a autonomia perdeu o sentido.

## Como a fábrica aprende

Queremos separar a detecção da investigação. O detector descreve uma condição verificável.
Outro agente investiga o contexto e explica o que justificaria agir ou preservar o estado atual.
O dono continua responsável pelos julgamentos e pelas autorizações que lhe cabem.
Quem propõe a mudança precisa demonstrar seu efeito, e uma verificação independente o confere.

Um documento sem link pode ser um guia difícil de encontrar ou um registro histórico usado
por um programa. Os dois podem satisfazer a mesma regra. A proposta é guardar a razão
para distingui-los e procurar também o erro inverso, como um guia esquecido que o detector
deixou passar. Uma execução sem alertas, por si só, não mede quantos problemas escaparam.

A fábrica pode aprender em qualquer nível, inclusive em `shadow`. A ideia é testar uma
melhoria por vez (*hill climbing*) e comparar cada candidata com a versão em uso.
Usamos casos conhecidos para ajustar a regra e casos inéditos para verificar se ela
reduz alertas desnecessários sem perder detecções úteis. Um precedente pode orientar
a investigação. Sozinho, ele não apaga um achado, não autoriza mudanças e não promove o cleaner.

## Cinco missões propostas

Cada missão responde a uma pergunta. As evidências abaixo orientam o planejamento.
Prazos, critérios de aceite e autorizações pertencem a cada contrato. Esta visão
não aprova missões, promoções nem merges.

| Missão | O que precisamos aprender | Que evidência procurar |
|---|---|---|
| M1 · Execução confiável | Podemos confiar no que chega ao dono? | Comparar horários previstos, execuções e entregas. Uma falha precisa aparecer como falha, sem duplicar um aviso na retomada. |
| M2 · Operação contínua | O cleaner ajuda em repositórios reais e sabe parar? | Medir o tempo poupado e os falsos positivos por repositório. Demonstrar a suspensão automática diante de uma tentativa fora das regras e a retomada autorizada. |
| M3 · `propose` | Consegue transformar um achado em uma correção que o dono aceitaria? | Abrir um PR mínimo, mostrar o teste que falhava e passou e registrar o julgamento do dono, que decide o merge. |
| M4 · `merge-delayed` | Para uma classe restrita de correções, quando é seguro integrar após uma espera? | Demonstrar que a espera permite veto, que uma verificação reprovada bloqueia o merge e que a alteração final ainda atende às regras. |
| M5 · `merge-silent` | O dono pode deixar de acompanhar cada caso autorizado? | Observar uma correção real integrada sem intervenção por caso, verificar o resultado no destino e localizar a mudança no resumo. Uma falha chega ao dono e permite recuperação. |

As missões M4 e M5 estão congeladas por decisão do dono em 2026-12-29. A linha de
chegada do projeto para em `propose` (ver `AGENTS.md`, Project). As duas linhas da
tabela ficam como registro do caminho e só voltam ao planejamento depois que essa
linha de chegada for atingida e o dono decidir de novo.

### Como o aprendizado entra nas missões

Estas são propostas para os próximos contratos. Cada missão mantém os critérios que o dono
aprovou. A prova de suspensão automática e retomada autorizada continua pendente. Está fora
do [contrato aprovado da M2](https://github.com/pavani06/cleaners/issues/40#issuecomment-8171318752)
e a decisão sobre como demonstrá-la cabe ao contrato da M3.

- **M1 e M2.** Distinguir o que executou, o que o detector observou e o que o dono julgou.
  Preservar a forma de medir cada missão. Uma recomendação do investigador não vale como
  julgamento do dono.
- **M3.** A investigação por outro agente foi adiada. Na M3, um precedente não apaga achados,
  não substitui o julgamento do dono e não autoriza mudanças. Comparar
  um caso que exige mudança com outro que se deve preservar. Procurar omissões em uma
  amostra escolhida sem consultar os alertas. A [preparação da M3](https://github.com/pavani06/cleaners/issues/56)
  reúne as decisões sobre o piloto, o custo da investigação e o que fica para depois.

## Nove capacidades essenciais

1. **Motor de correção.** Produzir a menor mudança que resolve o achado. Se dois guias puderem ser o destino, deixar a escolha para uma pessoa.
2. **Controle de permissões.** Conferir o nível, os caminhos e as ações permitidas antes de agir. Um link quebrado em arquivo protegido continua protegido.
3. **Verificação independente.** Reproduzir a falha e testar o resultado sem depender da afirmação de quem gerou a correção. Conferir também o restante da alteração.
4. **Histórico de competência.** Relacionar propostas, julgamentos, falhas e reversões ao cleaner e ao repositório. Acertar em um projeto não concede autonomia em outro.
5. **Suspensão e recuperação.** Interromper uma tentativa indevida, identificar o que mudou e permitir a reversão. Seguir as regras de retomada antes de voltar a operar.
6. **Comunicação consolidada.** Mostrar no resumo o que mudou, o que falhou e o que exige decisão, com um caminho até a evidência de cada caso.
7. **Investigação independente.** Conferir o fato e a utilidade de intervir antes de propor uma mudança. Registrar a dúvida quando faltar contexto.
8. **Biblioteca de evidências.** Guardar a justificativa, a decisão e o resultado por cleaner, versão e repositório. Compartilhar apenas exemplos sintéticos autorizados e sem dados do projeto de origem.
9. **Busca de omissões.** Confrontar a detecção com problemas plantados, revisões independentes e correções descobertas por outras vias. Separar uma falha de execução de uma omissão da regra.

## Quando rever o caminho

Se o verificador aceitar um link válido que leva ao guia errado, revisar o critério de
correção antes de ampliar a autonomia. Uma contagem de links acessíveis não mede esse erro.

Os [níveis e as regras de retomada](../schema/README.md#levels) valem por cleaner e
repositório. O dono decide a mudança de nível pelo PR das regras daquele repositório.
Para saber o que está em andamento, consulte os [marcos do projeto](https://github.com/pavani06/cleaners/milestones)
e o contrato da missão. Ao mudar a direção, explique no PR qual evidência motivou a revisão.
