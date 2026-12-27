# AUR API update TODO

Fecha de revision: 2026-12-26

## Conclusion

No se identifica una migracion urgente ni un cambio incompatible que requiera pasar de
RPC v5: la integracion actual usa `/rpc/v5/search/{arg}` y `/rpc/v5/info`, que siguen
siendo compatibles con la API vigente. Los parametros legacy `v=5&type=info` usados
por `get_aur_info()` tampoco bloquean las consultas y las respuestas probadas en vivo
tienen el formato esperado (`search` y `multiinfo`).

Si hay tareas recomendadas de compatibilidad y robustez. Son mejoras preventivas, no
una indicacion de que la API actual haya roto apt-pac.

Fuentes consultadas:

- [Aurweb RPC interface](https://wiki.archlinux.org/title/Aurweb_RPC_interface)
- [AUR RPC Swagger/OpenAPI](https://aur.archlinux.org/rpc/swagger)
- [AUR RPC OpenAPI JSON](https://aur.archlinux.org/rpc/openapi.json)

## Comparacion con apt-pac

- `src/apt_pac/aur.py` usa RPC v5 y un `User-Agent` (`apt-pac/{version}`), acorde a la
  proteccion actual contra bots.
- Busqueda e info usan GET y manejan las respuestas `search`/`multiinfo`.
- La consulta de info incluye `v=5&type=info`, parametros propios de la especificacion
  antigua. Pueden omitirse en el endpoint path-based v5.
- `get_aur_info()` no divide automaticamente las consultas grandes; las llamadas
  masivas pueden exceder los limites de URI descritos por la documentacion.
- `search_aur()` usa `urllib.parse.quote(query)` sin fijar `safe=""`.
- Las funciones no explotan los endpoints actuales de `suggest`/`suggest-pkgbase`
  ni un modo POST de info; no son necesarios para el flujo actual.
- El esquema actual de resultados detallados puede incluir `Keywords` y
  `CoMaintainers`; apt-pac no tiene una dependencia funcional conocida de esos campos.

## Cambios recomendados

### P1 - Robusto y facil de mantener

- [x] Canonicalizar `get_aur_info()` a `/rpc/v5/info?arg[]=...` sin `v` ni `type`,
      conservando `arg[]` correctamente codificado.
- [x] Definir el lote de `get_aur_info()` y dividir automaticamente por lotes seguros
      (objetivo inicial: 200 paquetes o menos), en lugar de depender de cada llamador.
- [x] Usar `urllib.parse.quote(query, safe="")` para el segmento de busqueda.
- [x] Rechazar consultas de busqueda de menos de dos caracteres antes de llamar a la
      RPC, ya que la API exige al menos dos caracteres.
- [x] Evitar falsos fallos ante errores RPC: distinguir respuestas `error` de
      respuestas validas vacias y conservar el ultimo mensaje del servidor en
      `aur._last_rpc_error`; los errores no se almacenan en caché.

### P2 - Limites y carga

- [x] Manejar el limite de 5000 resultados de busqueda y pedir al usuario que refine
      consultas que puedan excederlo.
- [ ] Documentar en la ayuda/comandos el limite y el comportamiento de refinamiento.
- [ ] Revisar el tamaño real de URI frente al limite del servidor y usar lotes menores
      si las pruebas muestran que 200 no cabe de forma segura en todos los casos.
- [ ] En operaciones masivas repetidas, evaluar los archivos de metadatos AUR
      (`packages-meta-v1.json.gz` / `packages-meta-ext-v1.json.gz`) para reducir trafico
      RPC y limitar su uso a actualizaciones masivas.

### P3 - Funcionalidades opcionales

- [ ] Valorar `/rpc/v5/suggest/{arg}` y `/rpc/v5/suggest-pkgbase/{arg}` para
      completado o sugerencias rapidas de nombres.
- [ ] Valorar las busquedas actuales por `keywords` y `comaintainers` si se exponen
      filtros de busqueda en la interfaz.
- [ ] Mantener una matriz pequena de pruebas contra respuestas reales/mockeadas para
      `search`, `multiinfo`, `error`, respuestas vacias y lotes grandes.

## Criterio de aceptacion

- Las consultas de busqueda e info siguen funcionando contra los endpoints v5 actuales.
- Ninguna llamada de info enviada por apt-pac depende de parametros legacy.
- Las consultas masivas se hacen en lotes y no se excede el limite practico de URI.
- Una consulta de busqueda corta o con demasiados resultados produce una respuesta
  comprensible, no una lista vacia silenciosa.
- Las pruebas unitarias existentes siguen pasando y los casos nuevos cubren los limites
  y respuestas de error descritos arriba.
