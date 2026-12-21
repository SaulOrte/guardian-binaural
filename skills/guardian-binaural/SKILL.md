---
name: guardian-binaural
description: Guardián de cambios en Odoo multi-repo (19.0 y maintenance-*, también submódulos de docker-odoo): herencia entre repos, invariantes, flujos de tests existentes, causa raíz, super() roto, calidad de los tests del PR y ejecución base vs cambio en tu contenedor, corriendo solo los tests que cruzan lo tocado. Úsalo antes de abrir o aprobar un PR.
---

# Guardián de ramas de mantenimiento

Una sola skill, ejecutada sobre la **raíz del espacio de trabajo** (normalmente `src/`, la carpeta
que contiene los repos: p. ej. repo-a, repo-b, enterprise...). Analiza todos los repos a la vez
porque la herencia de módulos cruza repos.

## Ejecutar

El script vive junto a esta skill (`scripts/guardian.py`, en el directorio base de la skill):

```bash
python3 <dir-de-la-skill>/scripts/guardian.py            # expediente de cada repo/worktree con cambios
python3 <dir-de-la-skill>/scripts/guardian.py report A..B   # un rango explícito del repo donde estás
python3 <dir-de-la-skill>/scripts/guardian.py --container NOMBRE   # verifica contra Odoo core en tu contenedor
python3 <dir-de-la-skill>/scripts/guardian.py consistency [--candidate x.yml]
python3 <dir-de-la-skill>/scripts/guardian.py hooks      # una vez: regenera la línea base en cada pull
python3 <dir-de-la-skill>/scripts/guardian.py run --container NOMBRE   # EJECUTA los flujos en Odoo (base vs cambio)
python3 <dir-de-la-skill>/scripts/guardian.py clean --container NOMBRE # borra las bases zz_guardian_*
```

**Ahorra tiempo y tokens:** usa `--brief` (salida corta; el informe completo queda en `<raíz>/.guardian/last-report.md`
o `last-run.md`, léelo solo si hace falta). `--no-fetch` evita la red; `fetch_ttl` (segundos) en `.guardian/conf.json`
evita repetir el fetch entre comandos seguidos.

En `run`, por defecto se hacen solo las pruebas necesarias:
- Los tests existentes, los de flujo y los del PR comparten **una base y una corrida** en el cambio.
- De los módulos tocados solo corren los tests que **cruzan lo tocado** (modelo o método tocado, setup que el PR
  modifica, tests del PR). Un módulo sin evidencia en el catálogo corre entero. `--all-module-tests` los corre todos.
- La base solo corre la discriminación de los tests del PR y **los tests que fallaron en el cambio**.
  `--full` contrasta siempre todo con la base (detecta ELIMINADO y ARREGLADA en ejecución).
- `--parallel` corre cambio y base a la vez.

**Docker-odoo:** los repos pueden ser submódulos del ensamblador. La base es la línea más cercana entre `X.Y` y
`maintenance-X.Y`; `--base RAMA` la fija. Enterprise se toma de `INSTANCE_ADDONS` del contenedor.

**Corre desde dentro del repo del cambio.** En docker-odoo los submódulos son clones superficiales: desde la raíz, la
base de los repos vecinos puede salir mal. Confirma en el encabezado del expediente que la base y los repos son los que
esperas; si no, `--base` (`X.Y` para una tarea, `maintenance-X.Y` para un ticket).

**El PR de otro, sin cambiar tu checkout:**

```bash
git fetch origin pull/<n>/head:refs/guardian/pr-<n>
python3 <dir-de-la-skill>/scripts/guardian.py report $(git merge-base origin/<base> refs/guardian/pr-<n>)..refs/guardian/pr-<n> --container NOMBRE --brief
```

- Si no detecta el contenedor Odoo, **pregunta su nombre al usuario** (o `--container`). El runner solo escribe en
  bases `zz_guardian_*`, pero **nunca lo apuntes a un contenedor con datos de cliente** que importen. Avisa antes de
  `run` que instala módulos y tarda minutos la primera vez; al terminar, `clean`.
- La línea base se regenera sola cuando una rama base avanza. Vive en `<raíz>/.guardian/`, fuera de
  cualquier repo; ninguna rama recibe archivos de esta herramienta.

## Las tres capas de invariantes

1. **Código** (automática): lo que el código hace hoy en la rama base. Es la fuente de verdad.
2. **Intención declarada** (automática): docstrings, `string`, `help` y specs de apoyo; se contrastan con el código.
3. **Implícitas por finalidad** (las formulas tú, como propuesta): lo que el campo o función debe cumplir
   aunque nadie lo haya escrito. Paso 5 abajo.

## Pasos de la revisión

1. Ejecuta el script desde la raíz (o desde el repo/worktree a revisar).
2. Lee el **diff completo** de cada repo; el expediente orienta, no lo sustituye.
3. Para cada miembro tocado revisa la cadena de herencia (entre repos) y que los módulos aguas abajo
   sigan produciendo el mismo resultado final. Atiende `ALERTA`, `SIN-SUPER` y `ELIMINADO`.
4. Para cada invariante activada, razona si el cambio puede romperla; si puedes, ejecútala en el
   contenedor del usuario.
5. **Invariantes implícitas (finalidad).** Con el "propósito declarado" y el código, formula qué DEBE
   ser siempre verdad por la finalidad del campo o función (un total es la suma de sus partes; un
   derivado da lo mismo calculado desde cero, editado o recalculado) y contrasta con lo que el código
   hace. Márcalas `origen: inferida, estado: propuesta`: no son oficiales hasta que las apruebe el
   dueño de la vertical.
6. **Cadena de micro-efectos.** Con el cono de efectos verifica los valores FINALES, no solo el campo
   tocado: cada salto puede estar dentro del redondeo y aun así acumular un desvío.
7. **Calidad del cambio** (sección 3g del expediente): antes de aprobar, el cambio debe ser **quirúrgico y atacar el
   origen**, no un parche.
   - ¿Los escritores del campo que corrige son todos? ¿Hay un módulo ascendente que lo escribe (origen
     probable)? ¿Hay `AJUSTE-TRAS-SUPER`, `EXCEPCION-TRAGADA`, guardas de caso especial o literales concretos? Si
     el arreglo está aguas abajo de donde nace el valor, dilo y señala dónde corregirlo.
   - Cirugía: tamaño, dispersión, ruido de formato, manifiesto sin versión, cambio sin tests.
   - Tests del PR: ¿los nuevos fallan antes y pasan después (`DISCRIMINA`)? ¿alguno debilita aserciones o es
     vacío? ¿reutilizan el setup existente (`NO-REUTILIZA-SETUP`) o el PR modifica un setup compartido que
     afecta a muchos tests?
8. **¿Hace falta lo agregado?** (3g, "¿Hace falta lo agregado?"): reducir código y columnas innecesarias.
   - Funciones nuevas: `FUNCION-UN-LLAMADOR` (corta y con un solo llamador: ¿cabe en él?), `FUNCION-DUPLICADA`
     (casi igual a otra del modelo: reutilízala o parametrízala), `FUNCION-SIN-LLAMADOR` (¿quién la usa?).
   - Campos nuevos: cada campo debe justificar su columna. `CAMPO-CALCULADO-ALMACENADO` (¿se busca, agrupa o
     reporta por él? si no, sin `store`), `CAMPO-COPIA` (relacionado almacenado), `CAMPO-BANDERA` (booleano
     creado solo para validar o decidir algo: ¿basta un `@api.constrains`, el contexto o un cálculo sin
     almacenar?), `CAMPO-PARECIDO` (ya existe uno casi igual: reutilízalo).
   - Lógica repetida en otro lugar (otro modelo, archivo o módulo, buscando en los módulos tocados y sus
     ancestros): `REUTILIZAR-EXISTENTE` (ya existe una casi igual: llámala) y `LOGICA-REPETIDA` (el cambio la
     escribe en dos lados: propón unificarla en una **utilidad común** —mixin `models.AbstractModel` o una
     función en `tools/`— en el módulo del que dependen ambos, que el informe sugiere, y llamarla desde los
     dos lados). Aunque el script no lo marque, si ves el mismo bloque repetido en varios métodos, propón
     extraerlo a esa utilidad común para que pueda llamarse desde otros lados.
   - `SOBRESCRITURA-COMPLETA`: hereda el método entero sin `super()` copiando al padre para un cambio pequeño;
     pide `super()` y ajustar, o un hook en el padre.
   Son señales: confírmalas en el diff y, si se sostienen, propón la alternativa concreta (dónde va la lógica,
   qué campo existente sirve, qué hook usar). Busca también lo que el script no ve: lógica repetida entre
   modelos, campos almacenados que solo usa una vista y que podrían ser `compute` sin `store`.
9. **Campos y el asistente de importación** (sección 3h). Por cada campo **nuevo o tocado** el cambio debe
   decir si, para los casos que plantea el ticket, ese campo:
   (a) **entra** en el asistente de importación del módulo tal cual;
   (b) **no debe aparecer** (lo calcula la localización o solo lo escribe el código): ocultarlo en el filtro
   de `base_import.import` del módulo (`get_fields_tree`);
   (c) **entra con validación**: comprobarlo al importar (`_load_records` con `import_file` en el contexto) y
   una prueba que importe un valor inválido.
   La sección dice si el asistente ya lo ofrece (Odoo ofrece todo campo que no es de solo lectura), si algún
   filtro lo oculta y qué validaciones al importar tiene el modelo. Si ni el ticket ni el PR lo especifican,
   márcalo **DECISIÓN-IMPORTACION pendiente** y pídelo al autor o a producto antes de aprobar; no lo decidas tú.
10. **Ejecuta.** Corre `guardian.py run --container NOMBRE`: ejecuta los tests existentes de lo tocado, los
   escenarios y las pruebas que el propio runner inventa (mutaciones de entradas, identidades contables).
   Interpreta los veredictos:
   - `NUEVA-FALLA`, `ELIMINADO`, `REGRESION-CONSISTENCIA`, `CAMBIO-COLATERAL`, `INCONSISTENTE [NUEVO]` e
     `INVARIANTE-ROTA [NUEVO]` bloquean hasta explicarse.
   - `CAMBIO-RELACIONADO` es plausiblemente intencional pero **no está confirmado**: contrástalo con la causa
     raíz que formulaste y pide confirmación a producto; no lo des por bueno por ser "relacionado".
   - `PREEXISTENTE` no se le achaca al cambio, pero menciónalo.
   - **Flujos que cruzan lo tocado** (sección 3f y fase "Tests por flujo"): son los tests de OTROS módulos o
     repos que recorren el modelo cambiado. Una `NUEVA-FALLA` ahí es la señal más valiosa: el cambio rompió
     un flujo que nadie tocó. Si el expediente dice que ningún test recorre lo tocado, repórtalo como hueco.
   - **Impacto indirecto en los dos sentidos**: lee "alcance cruzado" (hacia adelante, hacia atrás y vecindad
     de flujo). Un cambio de facturación puede alterar OV/OC, pagos o retenciones, y un cambio en la OV o OC
     puede romper la factura. Si el informe dice **SIN OBSERVAR (impacto no verificado en OV/OC)**, no lo des
     por verificado: dilo y propón un escenario que observe ese flujo (ver `sale_invoice_roundtrip.py`).
   Si no hay escenarios ni tests para lo tocado, dilo: es un hueco de cobertura. Para pruebas nuevas, propón
   a la vertical un escenario con `INPUTS`/`build`/`edit_to` (ver `scenarios/examples/`).
11. Los miembros sin cobertura se reportan como aviso; no se inventan invariantes oficiales.

## Reglas sobre el ticket

- El ticket es una **PROPUESTA** de alguien que puede no conocer el código; nunca una especificación
  exacta. Puede describir un síntoma, sugerir código que debe ignorarse o equivocarse de causa.
- Antes de evaluar la solución, formula tú la **causa raíz**: traza el flujo hasta el origen del dato
  incorrecto. Si lo pedido solo tapa el síntoma, dilo y explica dónde está el origen.
- Contrasta al final: ¿corrige la causa o el síntoma? Si difiere del ticket, manda la causa raíz.

## Límites

- **No edites `invariants/**`.** Cambiarlas es decisión de producto (dueño de la vertical). Si una
  invariante ya no aplica, redacta la propuesta con evidencia y causa raíz; no la apliques.
- Los datos de la empresa no salen de ella: no envíes código ni tickets a servicios externos.
- No hagas push, comentarios en el PR ni cambios en el ticket salvo que el usuario lo pida.
- Sin escenarios aplicables el análisis es solo estático; dilo en el veredicto. El runner solo cubre los
  escenarios que existan.

## Salida

Veredicto en lenguaje de negocio (qué resultado final podría cambiar y dónde), causa raíz identificada,
invariantes revisadas, riesgos sin cobertura y lo que no pudiste verificar. Incluye siempre la tabla de
campos nuevos o tocados con su decisión de importación (entra / no aparece / entra con validación / pendiente)
y el código o los campos que sobran con su alternativa.

**Para pegar en el PR:**

- **La base y el rango** con que se corrió, y el comando exacto.
- **Los bloqueantes:** cada uno corregido o explicado en una línea (p. ej. `SUDO-AÑADIDO en _propagate…: escribe en
  compañías hijas que el usuario no ve; acotado a los campos fiscales`). Un veredicto que bloquea se corrige o se
  explica; nunca se borra ni se debilita un test para que el runner quede en verde.
- **Lo que no se verificó:** runner no corrido, flujos sin escenario, flujos cuyos módulos no se pudieron instalar
  juntos, repos vecinos sin historia.

Chequeo antes de pegarlo: quien lea solo la primera y la última línea, ¿sabe si guardian encontró algo que bloquea y
qué quedó sin verificar?
