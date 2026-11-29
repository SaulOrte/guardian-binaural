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
- **Expediente por cambio**: ticket (como propuesta), impacto, invariantes activadas, contraste,
  propósito declarado, cono de efectos, coherencia, riesgo sin cobertura y comando de pruebas.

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

- **Las capas 1 y 2 detectan dónde mirar; todavía no ejecutan Odoo.** Verifican estructura (cadenas,
  `super()`, dependencias, coherencia), no que un monto concreto salga bien. Falta un runner de
  *equivalencia de caminos* (crear desde cero vs. editar vs. recalcular vs. ciclo de borrador) que ejecute
  las invariantes y detecte desvíos acumulados.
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
