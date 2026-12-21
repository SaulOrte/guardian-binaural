# guardian-binaural

Una skill de Claude Code (más sus scripts, sin dependencias) que **protege las ramas** (`19.0` y
`maintenance-*`) de proyectos Odoo con varios repos, sueltos o como submódulos de docker-odoo. Antes de que un PR llegue a la rama, comprueba que el cambio no dañe lo que
ya funcionaba: que respete la herencia real de módulos entre repos, que cumpla las **invariantes** del código y
que los **flujos que ya existen** (los de sus propios tests) sigan dando el mismo resultado, para que un cambio
mínimo no provoque una sucesión de micro-desajustes que solo se vean al final.

## Cómo funciona, de un vistazo

1. **Sincroniza** (solo, con hooks de git): lee la rama base de cada repo y genera la línea base — invariantes,
   cadenas de herencia, grafo de campos derivados y un catálogo de los flujos que recorren los tests.
2. **Expediente** (`guardian.py`): para un cambio, calcula su radio de impacto (módulos, descendientes en
   otros repos, cadena de herencia, vistas), contrasta con lo que el código hacía y muestra qué invariantes y
   qué flujos toca. Es análisis estático: no ejecuta Odoo.
3. **Runner** (`guardian.py run`): ejecuta en tu contenedor los tests existentes que cruzan lo tocado (también
   los de otros módulos y repos), los tests del PR, escenarios de varios caminos y pruebas que él mismo inventa.
   El cambio usa una sola base y una sola corrida; la base solo corre lo necesario para clasificar cada
   diferencia (lo que falla en el cambio y los tests del PR).
4. **La skill** guía a Claude para interpretarlo: causa raíz antes que ticket, invariantes implícitas como
   propuestas, y qué bloquea y qué solo requiere confirmación de producto.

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

- **Espacio de trabajo multi-repo.** Se usa sobre la raíz (normalmente `src/`) que contiene los repos. Los
  repos con ramas `maintenance-*` son *protegidos* (se indexa su código); los demás (enterprise,
  third-party...) son *externos* (solo sus manifests, para la herencia). Funciona desde la raíz, desde un repo
  o desde un worktree.
- **Radio de impacto.** Módulos tocados, descendientes en todos los repos, cadena de herencia de cada método o
  campo tocado, vistas heredadas en otros repos y miembros eliminados.
- **Contraste con la base.** Alerta si un cambio quita un `super()`, o si un override (nuevo o existente) no
  lo llama, incluso contra métodos de Odoo core (con tu contenedor).
- **Flujos reconocidos desde los tests existentes.** Cataloga la cadena de modelos que recorre cada test y
  selecciona los de cualquier módulo o repo que atraviesen lo tocado.
- **Impacto indirecto en los dos sentidos.** Hacia adelante (lo que el cambio alimenta), hacia atrás (lo que
  alimenta a lo tocado) y vecindad de flujo, medido con el registro real de Odoo; marca lo que ningún
  escenario observa (p. ej. órdenes de venta/compra).
- **Runner que ejecuta Odoo.** Tests existentes, escenarios y **pruebas que el propio runner inventa**
  (mutaciones de entradas), base contra cambio, con veredictos de *relacionado*, *colateral*, *regresión* y
  *preexistente*.
- **Calidad del cambio**: ¿mejora las pruebas?, ¿es quirúrgico?, ¿ataca el origen o pone un parche? Tests del
  PR debilitados o vacíos, tests que deben **fallar antes y pasar después**, reutilización del setup
  existente, tamaño y dispersión, señales de parche y otros escritores del mismo campo.
- **Coherencia entre invariantes** al generarlas y al proponer una nueva.
- **El ticket es una propuesta**, no una verdad: la revisión debe llegar a la causa raíz.

## Calidad del cambio: pruebas, cirugía y causa raíz

La sección "Calidad del cambio" del expediente (y las fases correspondientes de `run`) examina el propio PR:

- **Pruebas del PR.** Tests eliminados; aserciones menos o más débiles (`assertEqual` → `assertTrue`);
  tolerancias ensanchadas; tests desactivados (`skip`, `expectedFailure`); tests nuevos **sin aserciones** o
  con aserciones que no pueden fallar (`assertTrue(True)`); y tests nuevos que solo recorren el modelo del fix.
- **¿Fallan antes y pasan después?** `run` ejecuta los tests nuevos o modificados del PR contra el **código
  base** (la extracción base con solo los tests del cambio superpuestos) y contra el cambio. Un test que falla
  en la base y pasa en el cambio *demuestra* que captura el arreglo (`DISCRIMINA`); uno que pasa en ambos no
  demuestra nada (`NO-DISCRIMINA`, aviso: es válido para tests de caracterización); uno que falla con el
  cambio es un fallo (`FALLA-EN-CAMBIO`).
- **Setup existente.** Si una clase con tests nuevos hereda solo de `TransactionCase` y el repo ya tiene una
  clase de setup que arma los mismos modelos, lo señala (`NO-REUTILIZA-SETUP`) y sugiere cuál. Si el PR
  **modifica un setup compartido** (`setUp` o un helper), lista cuántos tests lo heredan y los ejecuta.
- **Combinaciones.** La selección de tests por flujo elige un representante por **(flujo × setup)**, no solo
  por flujo: cada setup existente (moneda, tipo de contribuyente, diarios...) se ejercita contra lo tocado.
- **Cirugía.** Líneas de producción, de tests y de documentación; ruido de formato; dispersión (módulos,
  modelos, métodos); cambios **sin tests**; y manifiestos **sin versión aumentada**.
- **Señales de parche** (evidencia, no prueba): excepciones tragadas, literales concretos en condiciones,
  `sudo()` o banderas de contexto añadidos, validaciones reducidas, guardas de caso especial y ajustes
  **después de `super()`** (corregir aguas abajo lo que se calcula arriba).
- **Origen vs síntoma.** Para cada campo que el cambio escribe, los **otros** miembros que también lo
  escriben (un arreglo parcial deja a los demás inconsistentes) y qué módulo ascendente de la cadena lo
  escribe (origen probable).

- **¿Hace falta lo agregado?** Funciones nuevas cortas con un solo llamador (`FUNCION-UN-LLAMADOR`), casi
  iguales a otra del modelo (`FUNCION-DUPLICADA`) o privadas sin llamador (`FUNCION-SIN-LLAMADOR`); campos
  nuevos calculados y almacenados (`CAMPO-CALCULADO-ALMACENADO`), relacionados almacenados (`CAMPO-COPIA`),
  booleanos creados solo para validar o decidir algo (`CAMPO-BANDERA`) o casi iguales a uno existente
  (`CAMPO-PARECIDO`); lógica nueva casi igual a otra de otro modelo, archivo o módulo (de los tocados y sus
  ancestros): si ya existía, `REUTILIZAR-EXISTENTE`; si el cambio la escribe en dos lados, `LOGICA-REPETIDA`
  con la propuesta de unificarla en una utilidad común (mixin `models.AbstractModel` o función en `tools/`)
  del módulo del que dependen ambos; y métodos heredados completos, sin `super()`, que copian al padre para cambiar poco
  (`SOBRESCRITURA-COMPLETA`).

Nada de esto *prueba* que algo sea la causa raíz: señala lo que suele delatar un parche y lo que la skill debe
cuestionar antes de dar el cambio por bueno.

## Campos y el asistente de importación

Por cada campo **nuevo o tocado**, la sección 3h del expediente dice si el asistente de importación nativo
(`base_import`) lo ofrece como columna (Odoo ofrece todo campo que no es de solo lectura), si algún filtro de
`base_import.import` de los repos lo oculta (por nombre o prefijo) y qué validaciones al importar tiene el modelo
(`_load_records*`, `load`). Siempre termina con **DECISIÓN-IMPORTACION pendiente**: para los casos del ticket el
cambio debe especificar si el campo entra tal cual, no debe aparecer (ocultarlo en el filtro) o entra solo con
validación al importar y su prueba. El guardián no decide: lo pide.

## Runner: ejecutar en Odoo

El expediente dice dónde mirar; el runner **ejecuta**, en tu contenedor, sobre el código base y el del cambio.

```bash
guardian.py run --container mi_contenedor              # tests existentes + escenarios, base vs cambio
guardian.py run ... --scenario scenarios/examples/invoice_foreign_currency.py
guardian.py run ... --no-tests | --no-mutate | --paths-only | --tests-descendants
guardian.py clean --container mi_contenedor            # borra las bases zz_guardian_*
```

**Flujos reconocidos desde los tests que ya existen.** Los repos ya contienen sus flujos (venta → factura →
pago → retención...) escritos como tests. Al sincronizar, el guardián los lee con AST (sin ejecutar nada) y
cataloga, por cada test, la **cadena de modelos que recorre** y los métodos que invoca, resolviendo `setUp`,
helpers y clases base aunque vivan en otro módulo u otro repo. Con ese catálogo un cambio selecciona los
tests de **cualquier módulo o repo** que lo atraviesen, no solo los del módulo tocado:

- *directos*: el test referencia el modelo tocado y llama al método tocado;
- *por flujo*: se elige un representante por cadena de flujo distinta (un hub como `account.move` aparece en
  miles de tests; la diversidad importa más que el volumen).

El expediente lo muestra en "Flujos que cruzan lo tocado" y `guardian.py run` los ejecuta en la base y en el
cambio (`--max-flow-tests N`, `--no-flow-tests`). Si ningún test recorre lo tocado, lo dice.

**De dónde salen las pruebas** (no solo las que alguien escribió):

1. **Tests existentes**: los de los módulos tocados y los **que cruzan lo tocado desde otros módulos o repos**
   (`--test-enable`, seleccionados por etiqueta `/módulo:Clase.método`), en la base y en el cambio: falla *nueva*,
   preexistente, arreglada y, sobre todo, tests **eliminados** (borrar un test esconde una regresión).
2. **Escenarios** (Python, los define la vertical): varios *caminos* que deben acabar en el mismo estado —
   desde cero, editando, cambiando la fecha, publicar→borrador→publicar, formulario.
3. **Pruebas inventadas por el runner (mutaciones).** Si el escenario declara `INPUTS`, `build` y
   `edit_to`, el motor cambia **una entrada cada vez** (×2, +17,31 que expone redondeos, quitar o duplicar
   una línea) y comprueba que construir desde cero con el valor nuevo dé lo mismo que *editar* el
   documento (`INCONSISTENTE`), que el cambio **sí mueva** los campos sensibles (`SIN-EFECTO` = dependencia
   muerta o desactualizada) y que se sigan cumpliendo las identidades.
4. **Identidades contables genéricas**, sin escenario ni base: el asiento cuadra, debe = haber,
   `amount_currency` cuadra y total = base + impuesto (`INVARIANTE-ROTA`).

**Impacto indirecto, hacia adelante y hacia atrás.** Un cambio en facturación puede alterar la orden de
venta o de compra, los pagos o las retenciones; y un cambio en la orden de venta puede romper la factura que
de ella nace. El runner lo mide con el **registro real de Odoo** (core incluido), en tres vistas:

- **Hacia adelante**: campos derivados que lo tocado alimenta (`@api.depends`), por modelo.
- **Hacia atrás**: de qué campos y modelos depende lo tocado, resolviendo rutas como
  `line_ids.price_subtotal` a través de las relaciones.
- **Vecindad de flujo** (≤2 relaciones): modelos enlazados aunque ningún cómputo lo declare, p. ej. la OV que
  al facturar copia precios a la factura. Los modelos "hub" (cuentas, diarios, partners) se muestran pero no
  se atraviesan.

Cada escenario declara qué modelos **observa** (`OBSERVES`). Si el efecto llega a una OV/OC que ningún
escenario observa, el informe lo marca: **SIN OBSERVAR (impacto no verificado en OV/OC)**. Los escenarios se
eligen también por esos modelos: tocar `sale.order` dispara el escenario que observa la factura de la venta,
y tocar `account.move` los que observan sus órdenes. El repo trae `sale_invoice_roundtrip` y
`purchase_bill_roundtrip` (facturar, editar, publicar→borrador→publicar y facturar→nota de crédito→refacturar,
observando factura **y** orden).

**¿Intencional o falla?** El runner no adivina intenciones, pero reúne la evidencia. Cuando el resultado de
referencia cambia entre base y cambio, reparte las diferencias según estén **relacionadas** con lo que el
cambio toca (identificadores del diff, miembros tocados y los campos derivados que Odoo calcula a partir de
ellos, leídos del registro real) o sean **colaterales**:

| Veredicto | Significa | ¿Falla la corrida? |
|---|---|---|
| `CAMBIO-RELACIONADO` | cambió algo que el cambio toca: plausiblemente intencional | no; producto lo confirma |
| `CAMBIO-COLATERAL` | cambió algo que el cambio ni menciona: probable falla | **sí** |
| `REGRESION-CONSISTENCIA` | un camino era equivalente y ya no, o una divergencia previa **empeoró** | **sí** |
| `PREEXISTENTE` | ya estaba así en la base y no empeora | no |
| `NUEVA-FALLA` / `ELIMINADO` (tests) | un test falla ahora / ya no se ejecuta | **sí** |

La decisión final sobre un cambio de comportamiento sigue siendo del dueño de la vertical; el ticket es solo
una propuesta.

Cómo corre sin tocar tus repos: el código base se extrae con `git archive` a `<raíz>/.guardian/code/` (sin
worktrees ni ramas), usa bases propias `zz_guardian_*` (la base se instala una vez; el cambio se actualiza
con `-u`) y cada camino y mutación corre en un savepoint que se revierte.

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
G=skills/guardian-binaural/scripts/guardian.py
python3 $G                                    # expediente de los repos/worktrees con cambios
python3 $G report A..B                        # un rango explícito del repo donde estás
python3 $G --container mi_contenedor          # verifica super() contra Odoo core
python3 $G run --container mi_contenedor      # ejecuta tests, escenarios y pruebas inventadas
python3 $G run --container mi_contenedor --parallel --brief   # más rápido y con salida corta
python3 $G run --container mi_contenedor --full     # contrasta todo con la base (más lento)
python3 $G sync [--force]                     # regenera la línea base (los hooks lo hacen solos)
python3 $G hooks                              # instala los hooks de git en cada repo
python3 $G consistency --candidate nueva.yml  # ¿la invariante nueva choca con las existentes?
python3 $G clean --container mi_contenedor    # borra las bases zz_guardian_* del runner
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

- **Las capas 1 y 2 verifican estructura** (cadenas, `super()`, dependencias, coherencia); lo numérico lo
  verifica el runner, y solo en lo que ejecuta: los tests existentes, los escenarios que alguien escriba (el
  repo trae un ejemplo con Odoo estándar) y las mutaciones de las entradas que esos escenarios declaren.
  Cubrir tu negocio (retenciones, libros, etc.) es trabajo de la vertical.
- **"Relacionado vs colateral" es una heurística**: usa nombres de campo (diff + registro de Odoo), no
  entiende la intención. Puede clasificar mal; por eso un cambio relacionado no se da por bueno, solo no
  bloquea.
- **El catálogo de flujos es estático y por nombres**: no ve modelos que un test obtiene por variables
  ajenas, ni flujos montados desde datos XML; un helper dinámico puede quedar fuera. La selección por flujo
  elige **un representante por cadena**, no todos los tests; instalar los módulos de varios repos para
  ejecutarlos puede tardar o fallar (se informa y no detiene la corrida).
- **Las señales de parche son heurísticas**: un `AJUSTE-TRAS-SUPER` es normal al extender un widget y un
  `LITERAL-EN-CONDICION` puede ser legítimo; son preguntas para quien revisa, no veredictos. "Otros
  escritores" se resuelve por nombre de campo y modelo, sin seguir el flujo de datos.
- **`NO-DISCRIMINA` no siempre es un defecto** (tests de caracterización, refactors); y un test que falla en la
  base solo porque usa una API nueva "discrimina" por una razón trivial.
- **Los tests existentes** se ejecutan para los módulos tocados (los descendientes con
  `--tests-descendants`, que puede tardar mucho). Un test inestable puede dar falsos positivos.
- Las mutaciones cambian una entrada a la vez: no encuentran fallos que solo aparecen al combinar varias.
- **La capa 3 depende del razonamiento de Claude**, no es automática; por eso entra como propuesta que
  aprueba producto.
- El runner asume el contenedor de Odoo con tus repos montados (`container_src`, por defecto
  `/home/odoo/src`), instala módulos en bases `zz_guardian_*` (la primera vez tarda minutos) y el cambio se
  actualiza con `-u`: cambios que exijan reinstalar (datos con `noupdate`) requieren `guardian.py clean`.
- El cono del expediente (estático) solo conoce campos calculados de los repos protegidos y sobreestima
  dependencias con punto; el del runner usa el registro real de Odoo. Ninguno ve el flujo de datos dentro de
  métodos Python (p. ej. `_create_invoices` copiando valores): eso solo aparece como vecindad de flujo y se
  verifica si un escenario lo observa.
- Que un modelo aparezca como alcanzado no prueba que se rompa: es un mapa de dónde verificar. Las listas de
  "otros modelos alcanzados y sin observar" pueden ser largas.
- La verificación de `super()` contra core necesita un contenedor y mira solo Odoo y enterprise.
- Las heurísticas de coherencia (cifras, polaridad) pueden dar falsos positivos/negativos.

## Estructura del repo

```
.claude-plugin/plugin.json        manifiesto (nombre, versión, descripción)
install.sh                        instala la skill (enlace o copia) y, opcionalmente, los hooks
skills/guardian-binaural/
  SKILL.md                        instrucciones para Claude: causa raíz, qué bloquea, límites
  scripts/
    guardian.py                   CLI único: report · run · sync · hooks · consistency · clean
    ws.py  sync.py                espacio de trabajo multi-repo y generación de la línea base
    codefacts.py  impact.py       hechos del código (AST) y radio de impacto entre repos
    flows.py                      catálogo de flujos desde los tests y selección por flujo y setup
    quality.py                    calidad del cambio: tests del PR, cirugía, señales de parche, escritores
    necesidad.py                  funciones, campos, lógica repetida y sobrescrituras que podrían sobrar
    importables.py                campos nuevos o tocados frente al asistente de importación
    consistency.py                coherencia entre invariantes
    runner.py  engine.py          runner (contenedor/bases) y motor que corre dentro de `odoo shell`
    compare.py                    comparación y veredictos (lógica pura)
  tests/                          batería de pruebas (espacios de trabajo sintéticos, `docker` falso)
scenarios/examples/               escenarios de ejemplo con Odoo estándar (factura, venta, compra)
```

## Pruebas

```bash
python3 -m unittest discover -s skills/guardian-binaural/tests -t skills/guardian-binaural -v
```

Usan espacios de trabajo sintéticos en carpetas temporales y un `docker` falso para la orquestación del
runner: no necesitan Odoo ni Docker. El motor se probó además contra Odoo 19 real.

## Velocidad y tokens

- `run` por defecto (antes `--fast`): el cambio corre primero; la base solo ejecuta la discriminación de los tests
  del PR y los tests que fallaron en el cambio. `--full` contrasta todo con la base (detecta `ELIMINADO` y
  `ARREGLADA` en ejecución).
- Tests existentes, por flujo y del PR comparten **una base y una corrida** en el cambio (antes eran tres bases:
  `headtest`, `headflow` y `headpr`). Si los módulos de flujo no se instalan juntos, el flujo se reporta como no
  ejecutado y lo demás sigue.
- De los módulos tocados solo corren los tests que cruzan lo tocado según el catálogo (modelo o método tocado,
  setup que el PR modifica, tests del PR). Un módulo sin evidencia corre entero; `--all-module-tests` los corre todos.
- `run --parallel`: los tests del cambio y de la base corren a la vez (son bases de datos distintas).
- Layout docker-odoo: submódulos del repo ensamblador, base más cercana entre `X.Y` y `maintenance-X.Y`
  (`--base` la fija) y enterprise desde `INSTANCE_ADDONS`.
- `sync` trae todos los remotos en paralelo; `--no-fetch` lo omite y `fetch_ttl` en `.guardian/conf.json`
  salta los fetch recientes. Los hooks corren en segundo plano y sin red.
- Un `docker exec` que agota el tiempo mata el `odoo` que dejó en el contenedor, y una instalación fallida
  borra su base para no reutilizarla a medio instalar.
- `--brief` (en `report` y `run`): sin texto fijo ni secciones vacías, conos recortados; el completo queda en
  `.guardian/last-report.md` / `last-run.md`.
