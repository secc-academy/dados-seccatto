# dados-seccatto

Painéis públicos do site seccatto.com, publicados em dados.seccatto.com.

Cada painel tem um programa em `pipeline/` que baixa os dados das fontes oficiais,
recalcula os números, roda checagens e grava um arquivo em `site/data/`. A tarefa
`.github/workflows/atualiza.yml` roda todos os dias às 7h17 de Brasília. Se uma
checagem falhar, a tarefa para e a página continua com os últimos números bons.

## Painéis

| Painel | Programa | Fontes |
|---|---|---|
| Estatais federais | `pipeline/estatais.py` | Secretaria de Coordenação e Governança das Empresas Estatais (dados abertos) e Tesouro Nacional (Resultado do Tesouro Nacional, tabela 2.2) |

## Rodar no computador

    pip install -r requirements.txt
    python pipeline/estatais.py                 # baixa das fontes
    python pipeline/estatais.py --local PASTA   # usa arquivos já baixados

## Publicação

O repositório precisa ser público para usar o GitHub Pages no plano gratuito.
Em Settings > Pages, a fonte é "GitHub Actions". O domínio dados.seccatto.com
precisa de um registro CNAME no provedor do domínio apontando para
secc-academy.github.io.
