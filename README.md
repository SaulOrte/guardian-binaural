# guardian-binaural

Una skill de Claude Code (más sus scripts) para proteger las **ramas de mantenimiento** de proyectos
Odoo con varios repos. Antes de que un PR llegue a la rama, comprueba que el cambio no dañe lo que ya
funcionaba: que respete la herencia real de módulos entre repos y las **invariantes** del código, para
que un cambio mínimo no provoque una sucesión de micro-desajustes que solo se vean al final.

## Las tres capas de invariantes

Una invariante es algo que debe seguir siendo cierto sin importar qué PR llegue. No salen de una sola
fuente: se construyen en tres capas, de la más objetiva a la más interpretativa.

| Capa | De dónde sale | Cómo se obtiene |
|---|---|---|
| **1. Lo que el código hace** | Restricciones (`@api.constrains`, SQL), campos calculados almacenados con sus dependencias, cadenas de herencia y quién llama a `super()`. | **Automática**, desde el código de la rama base. Es la fuente de verdad. |
| **2. Lo que el código dice que pretende** | Docstrings, `string` y `help` de campos/métodos, y los `openspec/specs` como apoyo de baja confianza. | **Automática**: se extrae y se muestra junto a cada miembro tocado. Se contrasta con el código (p. ej. el spec dice un valor por defecto y el código otro: manda el código). |
| **3. Lo que la finalidad exige aunque nadie lo escribió** | Un total es la suma de sus partes; un monto alterno es el contravalor de su base; un derivado da lo mismo calculado desde cero, editado o recalculado. | **Guiada por la skill**: Claude la formula razonando sobre propósito y código y la marca como *propuesta*. No es oficial hasta que la apruebe el dueño de la vertical. |

Sobre las tres capas actúan además:

- **Coherencia**: detecta choques entre invariantes al generarlas y al proponer una nueva (cifras
  distintas para lo mismo, polaridad opuesta, guards huérfanos, redundancia, zonas compartidas).
- **Cono de efectos**: a partir de lo tocado recorre los `@api.depends` hasta los valores finales, para
  verificar el final de la cadena y no solo el campo cambiado.
- **El ticket es una propuesta, no una verdad**: el expediente lo marca así y la revisión debe llegar a
  la causa raíz por su cuenta.

## Qué hace

- **Espacio de trabajo multi-repo.** Se usa sobre la raíz (normalmente `src/`) que contiene los repos.
  Los repos con ramas `maintenance-*` son *protegidos* (se indexa su código); los demás (enterprise,
  third-party...) son *externos* (solo sus manifests, para la herencia).
- **Radio de impacto.** Módulos tocados, descendientes en todos los repos, cadena de herencia de cada
  método o campo tocado y vistas heredadas en otros repos. Detecta miembros eliminados.
- **Contraste con la base.** Alerta si un cambio quita un `super()`, o si un override (nuevo o
  existente) no lo llama, incluso contra métodos de Odoo core (con tu contenedor).
- **Runner que ejecuta Odoo.** `guardian.py run` corre *escenarios de regresión* en tu contenedor y
  compara resultados (ver más abajo).
- **Expediente por cambio**: ticket (como propuesta), impacto, invariantes activadas, contraste,
  propósito declarado, cono de efectos, coherencia, riesgo sin cobertura y comando de pruebas.

## Runner: ejecutar los flujos en Odoo

El expediente dice dónde mirar; el runner **ejecuta**. Un *escenario* describe un flujo (p. ej. una factura
en moneda extranjera) con varios **caminos que deben converger al mismo estado final**: construirlo desde
cero, construirlo mal y editarlo, cambiar la fecha después, o publicar → borrador → publicar, o por el
formulario. Es la forma de capturar una invariante de la capa 3 ("un derivado da lo mismo calculado de
cualquier camino") y de ver desvíos acumulados de un centavo que ninguna prueba del fix detecta.

```bash
guardian.py run --container mi_contenedor            # base vs cambio de cada repo con cambios
guardian.py run --container mi_contenedor --scenario scenarios/examples/invoice_foreign_currency.py
guardian.py run ... --paths-only                     # solo equivalencia de caminos (sin base)
guardian.py clean --container mi_contenedor          # borra las bases zz_guardian_*
```

Dos preguntas con tres resultados posibles:

1. **Equivalencia de caminos** (en el código del cambio): cada camino contra el de referencia.
2. **Regresión** (base vs cambio): `CAMBIO-DE-COMPORTAMIENTO` (la referencia cambió: decide producto),
   `REGRESION-CONSISTENCIA` (un camino era equivalente y ya no, o una divergencia previa **empeoró**),
   `PREEXISTENTE` (ya estaba rota en la base: no se le achaca al cambio) y `MEJORA`.

Cómo se ejecuta sin tocar tus repos: el código base se extrae con `git archive` a `<raíz>/.guardian/code/`
(sin worktrees ni ramas), se usan bases propias `zz_guardian_*` (la base se instala una vez; el cambio se
actualiza con `-u`) y cada camino corre en un savepoint que se revierte. Los escenarios son Python y los
define el dueño de la vertical; el repo incluye uno de ejemplo con Odoo estándar (que, de hecho, muestra
que cambiar la fecha de una factura después de crearla difiere un centavo de crearla con esa fecha).
Configura `scenarios_dir` en `.guardian/conf.json` y el expediente indica qué escenarios aplican a cada
cambio.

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

- **Las capas 1 y 2 verifican estructura** (cadenas, `super()`, dependencias, coherencia), no que un
  monto concreto salga bien. Eso lo hace el runner, y solo para los **escenarios que alguien escriba**: el
  repo trae un ejemplo; cubrir tu negocio (retenciones, libros, etc.) es trabajo de la vertical.
- El runner asume el contenedor de Odoo con tus repos montados (`container_src`, por defecto
  `/home/odoo/src`), instala módulos en bases `zz_guardian_*` (la primera vez tarda minutos) y el cambio se
  actualiza con `-u`: cambios que exijan reinstalar (datos con `noupdate`) requieren `guardian.py clean`.
- **La capa 3 depende del razonamiento de Claude**, no es automática; por eso entra como propuesta que
  aprueba producto.
- El cono de efectos solo conoce campos calculados de los repos protegidos y sobreestima dependencias con
  punto (`line_ids.balance`).
- La verificación contra core necesita un contenedor y mira solo Odoo y enterprise.
- Las heurísticas de coherencia (cifras, polaridad) pueden dar falsos positivos/negativos.

## Pruebas

```bash
python3 -m unittest discover -s skills/guardian-binaural/tests -t skills/guardian-binaural -v
```

Usan espacios de trabajo sintéticos en carpetas temporales: no necesitan Odoo ni Docker.
