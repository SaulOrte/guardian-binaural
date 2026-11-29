# guardian-binaural

Una skill de Claude Code (más sus scripts) para proteger las **ramas de mantenimiento** de proyectos
Odoo con varios repos. Antes de que un PR llegue a la rama, analiza su diff contra la herencia real de
módulos entre repos y contra invariantes **generadas desde el código de la rama base**, para que un
cambio mínimo no dañe lo que ya funcionaba.

> Estado: análisis **estático**. Detecta dónde mirar y qué se rompe en la cadena de herencia; todavía no
> ejecuta las invariantes como pruebas (ver *Límites*).

## Qué hace

- **Espacio de trabajo multi-repo.** Se usa sobre la raíz (normalmente `src/`) que contiene los repos.
  Los repos con ramas `maintenance-*` son *protegidos* (se indexa su código); los demás (enterprise,
  third-party...) son *externos* (solo sus manifests, para la herencia).
- **Radio de impacto.** Módulos tocados, descendientes en todos los repos, cadena de herencia de cada
  método o campo tocado y vistas heredadas en otros repos. Detecta miembros eliminados.
- **Invariantes desde el código.** Restricciones (`@api.constrains`, SQL), campos calculados
  almacenados con sus dependencias y cadenas de herencia. Los `openspec/specs` se usan solo como apoyo
  de baja confianza: **manda el código**.
- **Contraste con la base.** Alerta si un cambio quita un `super()`, o si un override (nuevo o
  existente) no lo llama, incluso contra métodos de Odoo core (con tu contenedor).
- **Propósito declarado y cono de efectos.** Docstrings/`string`/`help` de lo tocado y la cadena de
  campos derivados que termina en valores finales.
- **Coherencia.** Detecta choques entre invariantes al generarlas y al proponer una nueva.
- **El ticket es una propuesta.** El expediente lo marca así; la revisión debe llegar a la causa raíz.

## Instalación

```bash
git clone <este-repo> guardian && cd guardian
./install.sh                   # enlaza la skill en ~/.claude/skills
./install.sh --project /ruta/a/src   # o solo para un espacio de trabajo
./install.sh --hooks /ruta/a/src     # además, regenera la línea base en cada pull/checkout
```

Requisitos: Python 3.9+, git. PyYAML opcional (si falta se usa `ruby`). Docker solo para verificar
contra Odoo core.

## Uso

Desde la raíz del espacio de trabajo (o desde un repo/worktree):

```bash
python3 skills/guardian-binaural/scripts/guardian.py             # expediente de lo que tiene cambios
python3 skills/guardian-binaural/scripts/guardian.py report A..B
python3 skills/guardian-binaural/scripts/guardian.py --container mi_contenedor
python3 skills/guardian-binaural/scripts/guardian.py consistency --candidate nueva.yml
```

O pídele a Claude Code que use la skill `guardian-binaural`.

Todo lo generado vive en `<raíz>/.guardian/`, **fuera de cualquier repo**: ninguna rama recibe archivos
de la herramienta. La línea base sale de `origin/<rama base>` (nunca del árbol de trabajo) y se regenera
sola cuando una base avanza. Configuración opcional en `<raíz>/.guardian/conf.json`:

```json
{"bases": {"repo-a": "maintenance-19.0"}, "protected": ["repo-a"],
 "ticket_url_template": "https://tu-tracker/{id}", "container_src": "/home/odoo/src"}
```

## Gobierno de las invariantes

Cambiar, agregar o eliminar una invariante oficial es **decisión del dueño de la vertical (producto)**;
el líder técnico apoya. Configura CODEOWNERS/protección de rama en tu repo para exigirlo. El expediente
avisa cuando un PR toca `invariants/**` y lo evalúa con las invariantes de la rama base, no con las suyas.

## Límites (honestos)

- No ejecuta Odoo: las invariantes no son aún pruebas ejecutables. Falta un runner de *equivalencia de
  caminos* (crear desde cero vs. editar vs. recalcular vs. ciclo de borrador) para detectar desvíos
  acumulados.
- El cono de efectos solo conoce campos calculados de los repos protegidos y sobreestima dependencias con
  punto (`line_ids.balance`).
- La verificación contra core necesita un contenedor y mira solo Odoo y enterprise.
- Las invariantes implícitas (finalidad) las formula el skill como *propuestas*; no son automáticas.
- Las heurísticas de coherencia (cifras, polaridad) pueden dar falsos positivos/negativos.

## Pruebas

```bash
python3 -m unittest discover -s skills/guardian-binaural/tests -t skills/guardian-binaural -v
```

Usan espacios de trabajo sintéticos en carpetas temporales: no necesitan Odoo ni Docker.
