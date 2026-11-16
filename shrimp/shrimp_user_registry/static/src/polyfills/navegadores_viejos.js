// @odoo-module ignore
/**
 * Funciones de JavaScript que Odoo 19 usa y que los navegadores de antes de
 * 2023 no tienen. Odoo trae parches solo para algunas (web/static/src/polyfills).
 *
 * El caso que lo motivó (15-nov-2026): Clark trabaja con Chrome 109, la última
 * versión para Windows 7 y 8.1. El editor de texto llama a
 * Array.prototype.toReversed (Chrome 110) al arrancar. Al fallar ahí, sus
 * piezas quedan a medio preparar, y cada clic en el texto del correo mostraba
 * «Cannot set properties of undefined (setting 'displayName')».
 *
 * Cada parche se instala solo si el navegador no trae la función: en uno
 * moderno este archivo no cambia nada.
 */
(function () {
    "use strict";

    function definir(objeto, nombre, valor) {
        if (objeto && !(nombre in objeto)) {
            Object.defineProperty(objeto, nombre, {
                value: valor,
                writable: true,
                configurable: true,
                enumerable: false,
            });
        }
    }

    function entero(valor) {
        const n = Math.trunc(Number(valor));
        return Number.isNaN(n) ? 0 : n;
    }

    // --- Arreglos: «cambiar copiando» (Chrome 110, Safari 16, Firefox 115) ---
    definir(Array.prototype, "toReversed", function () {
        return Array.prototype.slice.call(this).reverse();
    });
    definir(Array.prototype, "toSorted", function (comparar) {
        if (comparar !== undefined && typeof comparar !== "function") {
            throw new TypeError("toSorted: el comparador debe ser una función");
        }
        return Array.prototype.slice.call(this).sort(comparar);
    });
    definir(Array.prototype, "toSpliced", function (inicio, cantidad, ...nuevos) {
        const copia = Array.prototype.slice.call(this);
        if (arguments.length === 0) {
            return copia;
        }
        if (arguments.length === 1) {
            copia.splice(inicio);
        } else {
            copia.splice(inicio, cantidad, ...nuevos);
        }
        return copia;
    });
    definir(Array.prototype, "with", function (indice, valor) {
        const copia = Array.prototype.slice.call(this);
        const largo = copia.length;
        let i = entero(indice);
        if (i < 0) {
            i += largo;
        }
        if (i < 0 || i >= largo) {
            throw new RangeError("with: índice fuera de rango");
        }
        copia[i] = valor;
        return copia;
    });

    // --- Agrupar (Chrome 117, Safari 17.4, Firefox 119) ---
    definir(Object, "groupBy", function (elementos, clave) {
        const grupos = Object.create(null);
        let i = 0;
        for (const elemento of elementos) {
            const k = clave(elemento, i++);
            const propiedad = typeof k === "symbol" ? k : String(k);
            (grupos[propiedad] ||= []).push(elemento);
        }
        return grupos;
    });
    definir(Map, "groupBy", function (elementos, clave) {
        const grupos = new Map();
        let i = 0;
        for (const elemento of elementos) {
            const k = clave(elemento, i++);
            if (!grupos.has(k)) {
                grupos.set(k, []);
            }
            grupos.get(k).push(elemento);
        }
        return grupos;
    });

    // --- Operaciones de conjuntos (Chrome 122, Safari 17, Firefox 127) ---
    // El argumento puede ser cualquier «parecido a un Set»: con has() y keys().
    function claves(otro) {
        return otro instanceof Set ? otro : Array.from(otro.keys());
    }
    definir(Set.prototype, "union", function (otro) {
        const r = new Set(this);
        for (const e of claves(otro)) {
            r.add(e);
        }
        return r;
    });
    definir(Set.prototype, "intersection", function (otro) {
        const r = new Set();
        for (const e of this) {
            if (otro.has(e)) {
                r.add(e);
            }
        }
        return r;
    });
    definir(Set.prototype, "difference", function (otro) {
        const r = new Set();
        for (const e of this) {
            if (!otro.has(e)) {
                r.add(e);
            }
        }
        return r;
    });
    definir(Set.prototype, "symmetricDifference", function (otro) {
        const r = new Set(this);
        for (const e of claves(otro)) {
            if (this.has(e)) {
                r.delete(e);
            } else {
                r.add(e);
            }
        }
        return r;
    });
    definir(Set.prototype, "isSubsetOf", function (otro) {
        for (const e of this) {
            if (!otro.has(e)) {
                return false;
            }
        }
        return true;
    });
    definir(Set.prototype, "isSupersetOf", function (otro) {
        for (const e of claves(otro)) {
            if (!this.has(e)) {
                return false;
            }
        }
        return true;
    });
    definir(Set.prototype, "isDisjointFrom", function (otro) {
        for (const e of this) {
            if (otro.has(e)) {
                return false;
            }
        }
        return true;
    });

    // --- Promesas (Chrome 119); Odoo también lo trae, por si acaso ---
    definir(Promise, "withResolvers", function () {
        let resolve;
        let reject;
        const promise = new Promise((res, rej) => {
            resolve = res;
            reject = rej;
        });
        return { promise, resolve, reject };
    });
})();
