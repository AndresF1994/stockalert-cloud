# Fase 5 — Frontend (F5-1: base)

Estado: **F5-1 implementado**, pendiente de revisión. Tecnología confirmada: HTML5,
CSS3 y JavaScript con ES Modules, sin frameworks de frontend ni dependencias nuevas.

## 1. Arquitectura

- El frontend lo sirve el **servicio público** (`app.main`) en **`/app/`**, desde
  `app/static/`: un solo origen, así que no hace falta CORS y las cookies
  `__Host-` (`Secure`, `HttpOnly`, `SameSite=Strict`) funcionan directamente.
- Es una aplicación de una sola página con **navegación por hash** (`#/inicio`).
  El servidor no genera HTML.
- El servicio privado de administración (`app/admin/`) y el consumidor de
  eventos (`app/worker/`) **no** sirven el frontend.
- La raíz `/` no cambia (sigue respondiendo 404).

```
app/static/
  index.html              documento único, sin scripts ni estilos en línea
  css/base.css            variables, tipografía, diseño adaptable y tema oscuro
  css/componentes.css     tarjetas, avisos, botones y navegación
  img/icono.svg
  js/main.js              arranque: GET /yo, enrutado y navegación
  js/api.js               fetch del mismo origen, CSRF, ErrorLeer, evento de sesión inválida
  js/dom.js               construcción segura del DOM (texto y atributos permitidos)
  js/estado.js            identidad en memoria (nada persistente)
  js/enrutador.js         navegación por hash
  js/vistas/              inicio, sin-sesion, mensajes (error y ruta inexistente)
```

## 2. `GET /yo`

- Ruta protegida con `ActorDep`.
- Devuelve **únicamente** `usuario_id`, `uid`, `rol` (`ADMINISTRADOR` u
  `OPERADOR`) y `sede_id` (null para el administrador global).
- Responde 401 sin sesión, con la sesión revocada o con credenciales que no son
  de sesión.
- El frontend lo usa solo para mostrar u ocultar opciones; **el backend sigue
  autorizando cada operación**.

## 3. Seguridad

| Medida | Detalle |
|---|---|
| CSP de la aplicación (todas las respuestas salvo `/docs`) | Ver la lista detallada debajo de la tabla |
| CSP de `/docs` | Swagger UI desde `cdn.jsdelivr.net`. Su script en línea se autoriza **por hash SHA-256** calculado sobre el HTML de cada respuesta, nunca con `'unsafe-inline'` en scripts. Los estilos en línea sí se permiten, porque Swagger UI los necesita |
| Otras cabeceras | `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`, COOP y CORP `same-origin`, `Permissions-Policy` restrictiva y HSTS |
| Caché | API y errores: `no-store`. Estáticos: `no-cache` con revalidación por ETag |
| XSS | Solo `textContent` y una lista cerrada de atributos (`dom.js`). Enlaces solo del mismo origen. Prohibidos `innerHTML`, `eval` y manejadores en línea. Una prueba revisa el código fuente |
| CSRF | `api.js` copia la cookie `__Host-stockalert-csrf` en `X-CSRF-Token` en POST, PUT, PATCH y DELETE. Las peticiones usan `mode` y `credentials` `same-origin` |
| Credenciales | La cookie de sesión es HttpOnly y JavaScript nunca la lee. Sin `localStorage` ni `sessionStorage`. Ningún secreto ni configuración de Firebase en los estáticos |
| Rutas de los estáticos | Solo lectura (405 en otros métodos). No permiten salir del directorio |
| Superficie | Fuera del OpenAPI solo existen `/docs`, `/openapi.json` y el montaje `/app` (lo comprueba una prueba) |

**CSP de la aplicación**, directiva a directiva:
- `default-src 'none'`;
- `'self'` para scripts, estilos, imágenes, fuentes, `connect-src`, el manifiesto y `form-action`;
- `base-uri 'none'`, `frame-ancestors 'none'` y `object-src 'none'`;
- Trusted Types obligatorios (`require-trusted-types-for 'script'` y `trusted-types 'none'`).

## 4. Criterios de aceptación de F5-1 (cubiertos por `tests/test_frontend_base.py`)

1. `/app/` sirve el HTML, el CSS, los módulos JavaScript y el SVG con su tipo MIME y las cabeceras de seguridad. `/app` redirige a `/app/`.
2. Las rutas de la API no cambian. Las rutas de error también llevan las cabeceras.
3. `GET /yo` cumple el contrato de cuatro campos y se comporta igual en el modo `dev` (con `X-Usuario-Uid`).
4. `/docs` funciona con una CSP por hash.
5. La revisión estática del HTML y del JavaScript pasa, y los estáticos no contienen secretos.
6. El servicio privado no expone ni el frontend ni `/yo`.

## 5. Pendiente y fuera de F5-1

- **F5-2:** inicio de sesión con el SDK de Firebase y TOTP, inscripción de TOTP y cierre de sesión. Antes hay que decidir:
  - si el SDK se incluye en el repositorio con una versión fijada o se carga desde una CDN, y su efecto en la CSP (`connect-src` hacia `identitytoolkit` y `securetoken`, y una política de Trusted Types si el SDK la necesita);
  - cómo se entrega la configuración pública de Firebase.
- **Endpoints para fases posteriores:** listado de reservas por sede (F5-4) y catálogo con búsqueda o paginación (F5-3).
- **Por verificar en navegador real:**
  - que Swagger UI funcione con su CSP, en particular que no necesite `unsafe-eval`;
  - Trusted Types en Chrome;
  - las cookies `__Host-` en `http://localhost`.
- Swagger UI se carga desde la CDN con la versión mayor flotante (`swagger-ui-dist@5`) y sin SRI (comportamiento de FastAPI anterior a F5-1). Sigue pendiente decidir si `/docs` es público en producción (§8.16).
- **Pruebas de navegador** (p. ej. Playwright): exigen aprobar una dependencia. Por ahora son manuales.
