from odoo import models

# ----------------------------------------------------------------------
# Cuántos lotes hacen falta para que un promedio signifique algo
# ----------------------------------------------------------------------
# Con 1 lote no hay promedio: hay un dato. Con 2, un solo lote flojo mueve la
# media entre 10 y 30 puntos de rendimiento y no queda forma de distinguir un
# mal día de un mal proveedor. Desde 3 la media empieza a ser más estable que
# cualquiera de sus términos y —lo que de verdad decide una compra recurrente—
# ya existe un rango mínimo-máximo que enseña la dispersión.
#
# El número no es caprichoso: es el mínimo con el que el control de calidad por
# subgrupos acepta hablar de tendencia. Por debajo de eso esta pantalla NO
# esconde el dato (esconderlo sería peor: el comprador lo tiene y lo quiere
# ver), pero lo saca del ranking y lo muestra lote a lote, que es la única
# lectura honesta de una muestra de uno.
UMBRAL_LOTES = 3

# Reparto del puntaje por defecto (ver ShrimpProveedorRanking). Los tres se
# ajustan en Ajustes › CamaronMarket y tienen que sumar 1.
PESO_RENDIMIENTO_DEF = 0.45
PESO_CLASE_A_DEF = 0.25
PESO_CUMPLIMIENTO_DEF = 0.30


def _media(valores):
    """Media aritmética simple, o None si no hay nada que promediar."""
    return (sum(valores) / len(valores)) if valores else None


class ShrimpProveedorRanking(models.AbstractModel):
    """Qué rindió de verdad cada camaronera, según el parte de planta.

    La empacadora ya decide a quién le compra, pero hoy decide con el único
    número que tiene delante: el precio que ella misma publicó. El rendimiento
    real de cada proveedor —cuánto producto salió de cada cien libras que
    entraron, cuánto fue clase A, cuántas veces el lote no era lo anunciado—
    está guardado en cada verificación y no lo lee nadie.

    Abstracto a propósito: no hay nada que almacenar. Todo sale de
    shrimp.verification, que es la fuente y no debe duplicarse; un campo
    calculado en res.partner quedaría desincronizado en cuanto se corrigiera
    un parte, y además el mismo proveedor rinde distinto para cada comprador.
    """

    _name = "shrimp.proveedor.ranking"
    _description = "Ranking de proveedores por rendimiento verificado"

    # Solo entra lo que ya tiene veredicto: antes de eso el parte todavía se
    # puede corregir, y promediar borradores es fabricar una estadística.
    # 'rejected' entra a propósito: un lote rechazado es justamente el dato que
    # el comprador necesita para no repetir la compra.
    ESTADOS_VEREDICTO = ("approved", "approved_obs", "rejected")
    ESTADOS_EN_CURSO = ("received", "assigned", "in_field", "done")

    # Reparto del puntaje. Se publica en pantalla para que nadie tenga que
    # confiar en una caja negra:
    #   rendimiento 45 — es dinero directo: cada punto es producto que sale o
    #                    no sale de la misma libra pagada.
    #   clase A     25 — a igual rendimiento, la clase A se exporta y la C no.
    #   cumplimiento 30 — que el lote sea lo anunciado. Pesa casi tanto como el
    #                    rendimiento porque un incumplimiento no cuesta puntos:
    #                    cuesta reprocesar, renegociar o perder el embarque.
    PESO_RENDIMIENTO = PESO_RENDIMIENTO_DEF
    PESO_CLASE_A = PESO_CLASE_A_DEF
    PESO_CUMPLIMIENTO = PESO_CUMPLIMIENTO_DEF

    # ------------------------------------------------------------------
    # Parámetros (Ajustes › CamaronMarket › Reservas de cosecha y proveedores)
    # ------------------------------------------------------------------
    def _umbral_lotes(self):
        return self.env["shrimp.settings"].get_int(
            "shrimp_packer.ranking_min_lots", UMBRAL_LOTES, minimum=1)

    def _pesos(self):
        """(rendimiento, clase A, cumplimiento) en tanto por uno. Si los
        parámetros no suman 100 % se usan los de siempre: un puntaje con otra
        escala no se puede comparar con el que ya se publicó."""
        S = self.env["shrimp.settings"]
        pesos = (
            S.get_int("shrimp_packer.ranking_weight_yield", int(PESO_RENDIMIENTO_DEF * 100), 0, 100),
            S.get_int("shrimp_packer.ranking_weight_class_a", int(PESO_CLASE_A_DEF * 100), 0, 100),
            S.get_int("shrimp_packer.ranking_weight_compliance", int(PESO_CUMPLIMIENTO_DEF * 100), 0, 100),
        )
        if sum(pesos) != 100:
            return (self.PESO_RENDIMIENTO, self.PESO_CLASE_A, self.PESO_CUMPLIMIENTO)
        return tuple(p / 100.0 for p in pesos)

    def _pesos_pct(self, pesos=None):
        rend, clase_a, cumpl = pesos or self._pesos()
        return {"rendimiento": int(round(rend * 100)), "clase_a": int(round(clase_a * 100)),
                "cumplimiento": int(round(cumpl * 100))}

    def _params(self):
        """Umbral y pesos leídos UNA vez por cálculo (no una vez por proveedor)."""
        return {"umbral": self._umbral_lotes(), "pesos": self._pesos()}

    @staticmethod
    def _puntaje(pesos, rend, clase_a, cumplimiento):
        """Puntaje de conveniencia. Sin rendimiento no hay puntaje. Si la
        clase A no se midió no cuenta como 0 (hundiría al proveedor por un
        dato que falta): se reparte su peso entre rendimiento y cumplimiento."""
        if rend is None:
            return None
        p_rend, p_clase_a, p_cumpl = pesos
        if clase_a is None:
            resto = p_rend + p_cumpl
            if not resto:
                return None
            return (p_rend * rend + p_cumpl * cumplimiento) / resto
        return p_rend * rend + p_clase_a * clase_a + p_cumpl * cumplimiento

    # ------------------------------------------------------------------
    def _sin_porcentaje(self, texto):
        """Deja el texto apto para viajar en el qcontext de una página web.

        El render de website pasa el contexto por formato de cadena: un '%'
        suelto revienta la página entera con "incomplete format". Es el mismo
        motivo por el que el parte de planta no viaja en el qcontext del
        detalle de verificación.
        """
        return (texto or "").replace("%", " por ciento")

    # ------------------------------------------------------------------
    def _detalle_lote(self, v):
        """Una verificación reducida a lo que mira un comprador."""
        cumple, motivos = v.cumple_lo_publicado()
        return {
            "ref": v.name,
            "fecha": v.verified_date or v.create_date,
            "estado": v.state,
            "rendimiento": v.yield_pct or None,
            "clase_a": v.yield_class_a_pct or None,
            "metabisulfito": v.metabisulfite_ppm or None,
            "metabisulfito_res": v.metabisulfite_result,
            "sabor": v.taste_result,
            # La etiqueta se resuelve aquí y no en la plantilla: QWeb no
            # garantiza los builtins de Python, y duplicar el diccionario de
            # la selección en el XML lo condena a desincronizarse.
            "sabor_txt": dict(
                v._fields["taste_result"].selection).get(v.taste_result) or "—",
            "cumple": cumple,
            "motivos": [self._sin_porcentaje(m) for m in motivos],
            "lb_planta": v.weight_plant_lb or 0.0,
            "lb_enviadas": v.weight_sent_lb or 0.0,
            "basura_lb": v.trash_lb or 0.0,
            "sobrepeso_lb": v.overweight_lb or 0.0,
            "clase_a_lb": v.class_a_lb or 0.0,
            "clase_b_lb": v.class_b_lb or 0.0,
            "clase_c_lb": v.class_c_lb or 0.0,
        }

    # ------------------------------------------------------------------
    def _fila(self, proveedor, lotes, params=None, ofertas=None):
        """Los promedios de un proveedor, cada uno con su propia muestra.

        Cada métrica lleva su contador aparte y no el total de lotes: un lote
        puede traer pesada y no medición de metabisulfito. Decir "5 lotes" al
        lado de un promedio calculado sobre 2 es mentir con la verdad.
        """
        params = params or self._params()
        detalles = [self._detalle_lote(v) for v in lotes]

        rendimientos = [d["rendimiento"] for d in detalles if d["rendimiento"]]
        clases_a = [d["clase_a"] for d in detalles if d["clase_a"] is not None
                    and d["rendimiento"]]
        metas = [d["metabisulfito"] for d in detalles if d["metabisulfito"]]

        # Merma y basura sobre lo realmente pesado, no sobre lo facturado: son
        # libras que la empacadora paga y no procesa.
        mermas = [
            100.0 * (d["lb_enviadas"] - d["lb_planta"]) / d["lb_enviadas"]
            for d in detalles if d["lb_enviadas"] and d["lb_planta"]
        ]
        basuras = [
            100.0 * d["basura_lb"] / d["lb_planta"]
            for d in detalles if d["lb_planta"] and d["basura_lb"]
        ]

        incumplidos = [d for d in detalles if not d["cumple"]]
        cumplimiento = 100.0 * (len(detalles) - len(incumplidos)) / len(detalles)

        rend = _media(rendimientos)
        clase_a = _media(clases_a)

        # Sin rendimiento medido no hay puntaje: un proveedor no puede quedar
        # primero por no tener datos. El resto de la fila sigue visible.
        puntaje = self._puntaje(params["pesos"], rend, clase_a, cumplimiento)

        return {
            "proveedor": proveedor,
            "lotes": len(detalles),
            "suficiente": len(detalles) >= params["umbral"],
            "rendimiento": rend,
            "rendimiento_n": len(rendimientos),
            "rendimiento_min": min(rendimientos) if rendimientos else None,
            "rendimiento_max": max(rendimientos) if rendimientos else None,
            "clase_a": clase_a,
            "clase_a_n": len(clases_a),
            "metabisulfito": _media(metas),
            "metabisulfito_n": len(metas),
            "metabisulfito_fail": len(
                [d for d in detalles if d["metabisulfito_res"] == "fail"]),
            "sabor_rechazos": len(
                [d for d in detalles if d["sabor"] == "rejected"]),
            "merma": _media(mermas),
            "merma_n": len(mermas),
            "basura": _media(basuras),
            "basura_n": len(basuras),
            "incumplidos": len(incumplidos),
            "cumplimiento": cumplimiento,
            "rechazados": len([d for d in detalles if d["estado"] == "rejected"]),
            "lb_verificadas": sum(d["lb_planta"] for d in detalles),
            "ultima": max((d["fecha"] for d in detalles if d["fecha"]), default=False),
            "puntaje": puntaje,
            "detalles": detalles,
            "ofertas": (ofertas.get(proveedor.id, 0) if ofertas is not None
                        else self._ofertas_por_proveedor(proveedor).get(proveedor.id, 0)),
        }

    # ------------------------------------------------------------------
    def _ofertas_por_proveedor(self, proveedores):
        """{id proveedor: lotes publicados ahora mismo}, en UNA consulta.

        Sin esto el ranking es un informe; con esto es una compra: el que sale
        primero se puede comprar en el mismo clic.
        """
        if not proveedores:
            return {}
        grupos = self.env["shrimp.product"].sudo()._read_group([
            ("seller_partner_id", "in", proveedores.ids),
            ("active", "=", True),
            ("state", "=", "published"),
            ("available_qty", ">", 0),
        ], ["seller_partner_id"], ["__count"])
        return {socio.id: n for socio, n in grupos}

    def _ofertas_vivas(self, proveedor):
        """Compatibilidad: lotes publicados de un solo proveedor."""
        return self._ofertas_por_proveedor(proveedor).get(proveedor.id, 0)

    # ------------------------------------------------------------------
    ORDENES = {
        # clave -> (campo, descendente)
        "puntaje": ("puntaje", True),
        "rendimiento": ("rendimiento", True),
        "clase_a": ("clase_a", True),
        "cumplimiento": ("cumplimiento", True),
        "lotes": ("lotes", True),
        "metabisulfito": ("metabisulfito", False),
    }

    def ranking(self, empacadora, orden="puntaje"):
        """Todo lo que la empacadora sabe de sus proveedores, ya comparado."""
        V = self.env["shrimp.verification"].sudo()

        # scope adult: el rendimiento, la clasificación y el metabisulfito no
        # existen en una verificación de larva, y una empacadora no compra
        # larva. Mezclarlas metería ceros que hundirían promedios ajenos.
        base = [("buyer_partner_id", "=", empacadora.id), ("scope", "=", "adult")]
        verificaciones = V.search(
            base + [("state", "in", list(self.ESTADOS_VEREDICTO))],
            order="create_date desc")

        grupos = {}
        for v in verificaciones:
            if not v.seller_partner_id:
                continue
            grupos.setdefault(v.seller_partner_id, []).append(v)

        params = self._params()
        proveedores = self.env["res.partner"].browse([p.id for p in grupos])
        ofertas = self._ofertas_por_proveedor(proveedores)
        filas = [self._fila(prov, lotes, params, ofertas) for prov, lotes in grupos.items()]

        campo, desc = self.ORDENES.get(orden) or self.ORDENES["puntaje"]

        # Dos niveles a propósito. Primero manda la muestra: un proveedor con
        # un solo lote no puede encabezar un ranking por mucho que ese lote
        # haya salido redondo. Dentro de cada nivel manda el criterio pedido.
        # El None va siempre al fondo, no arriba por ser falsy.
        def clave(f):
            valor = f.get(campo)
            return (
                1 if f["suficiente"] else 0,
                1 if valor is not None else 0,
                (valor if desc else -valor) if valor is not None else 0.0,
            )

        filas.sort(key=clave, reverse=True)

        con_muestra = [f for f in filas if f["suficiente"]]
        return {
            "filas": filas,
            "orden": orden if orden in self.ORDENES else "puntaje",
            "umbral": params["umbral"],
            "proveedores": len(filas),
            "con_muestra": len(con_muestra),
            "lotes": len(verificaciones),
            "lb": sum(f["lb_verificadas"] for f in filas),
            "incumplidos": sum(f["incumplidos"] for f in filas),
            # Lo que todavía no puede entrar: sirve para que el comprador sepa
            # que el ranking se va a mover, y cuánto.
            "en_curso": V.search_count(
                base + [("state", "in", list(self.ESTADOS_EN_CURSO))]),
            "pesos": self._pesos_pct(params["pesos"]),
        }

    # ==================================================================
    # Lo primero que ve la empacadora al entrar: su mejor proveedor, por talla
    # ==================================================================
    # Orden comercial de las tallas. El código es texto libre ("U15", "21/25"),
    # así que ordenarlo alfabéticamente pone "U15" al final y "16/20" antes de
    # "21/25" solo por casualidad. Lo que no esté aquí va al final, en el orden
    # en que apareció: mejor una talla rara al fondo que una excepción.
    # Conviven dos nomenclaturas: la de cola (U15, 16/20, 21/25...) y la de
    # entero (20/30, 30/40, 40/50...), que es la que lleva un lote publicado
    # como entero. Van intercaladas por tamaño aproximado del animal: de más
    # grande a más chico, que es como se lee una lista de precios.
    ORDEN_TALLAS = ("U10", "U12", "U15", "16/20", "20/30", "21/25", "26/30",
                    "30/32", "30/40", "31/35", "36/40", "40/50", "41/50",
                    "50/60", "51/60", "60/70", "61/70", "70/80", "71/90",
                    "80/100", "91/110", "100/120")

    def _orden_talla(self, codigo):
        c = (codigo or "").strip().upper()
        return (self.ORDEN_TALLAS.index(c) if c in self.ORDEN_TALLAS
                else len(self.ORDEN_TALLAS))

    def por_talla(self, empacadora, proveedor):
        """Cuánto salió de cada talla, y de qué clase, en lo que ese proveedor
        le entregó a esta empacadora.

        Sale de shrimp.verification.line, que es donde el verificador anota
        libras por talla y clase. Se agrupa por talla y se suma por clase: el
        porcentaje de clase A de cada talla va sobre lo clasificado EN ESA
        talla, no sobre el lote, porque la pregunta del comprador es "la 31/35
        de este proveedor, ¿me sale A?", no "¿cuánto A trae en total?".

        El reparto ("share") va sobre el total clasificado del proveedor: dice
        qué tallas trae de verdad, que es lo que decide si conviene para el
        pedido que la planta tiene entre manos.
        """
        V = self.env["shrimp.verification"].sudo()
        verifs = V.search([
            ("buyer_partner_id", "=", empacadora.id),
            ("seller_partner_id", "=", proveedor.id),
            ("scope", "=", "adult"),
            ("state", "in", list(self.ESTADOS_VEREDICTO)),
        ])
        acum = {}
        for v in verifs:
            vistas = set()
            for l in v.line_ids:
                talla = (l.size_code or "").strip().upper()
                if not l.weight_lb or not talla:
                    continue
                t = acum.setdefault(talla, {
                    "talla": talla, "lb": 0.0, "a": 0.0, "b": 0.0, "c": 0.0, "lotes": 0,
                })
                t["lb"] += l.weight_lb
                t[l.quality_class if l.quality_class in ("a", "b", "c") else "c"] += l.weight_lb
                # Normalizada: " 31/35" y "31/35" del mismo lote cuentan una vez.
                if talla not in vistas:
                    t["lotes"] += 1
                    vistas.add(talla)

        total = sum(t["lb"] for t in acum.values()) or 0.0
        filas = []
        for t in acum.values():
            # Las tres clases van en porcentaje sobre lo clasificado EN ESA talla
            # (antes B y C salían en libras junto a la A en %, y se leía mal).
            t["clase_a"] = (100.0 * t["a"] / t["lb"]) if t["lb"] else None
            t["clase_b"] = (100.0 * t["b"] / t["lb"]) if t["lb"] else None
            t["clase_c"] = (100.0 * t["c"] / t["lb"]) if t["lb"] else None
            t["share"] = (100.0 * t["lb"] / total) if total else 0.0
            filas.append(t)
        filas.sort(key=lambda t: self._orden_talla(t["talla"]))

        # La "mejor talla" exige peso real detrás: una talla con 30 lb al 100 %
        # de clase A no es la fortaleza del proveedor, es un residuo.
        con_peso = [t for t in filas if total and t["share"] >= 10.0 and t["clase_a"] is not None]
        mejor = max(con_peso, key=lambda t: (t["clase_a"], t["lb"])) if con_peso else None
        return {"filas": filas, "total_lb": total, "mejor": mejor, "lotes": len(verifs)}

    def dashboard_empacadora(self, empacadora):
        """Lo que la empacadora necesita ver de entrada, sin buscarlo.

        Devuelve None cuando no hay nada verificado: la portada no debe
        enseñar un tablero vacío con ceros, que se lee como que el sistema no
        funciona. Sin datos, sencillamente no aparece.

        El líder es el mismo que corona /marketplace/suppliers —se reutiliza
        ranking() tal cual— para que la portada y el ranking nunca digan dos
        nombres distintos.
        """
        r = self.ranking(empacadora, orden="puntaje")
        # El líder necesita muestra suficiente Y puntaje: uno sin rendimiento
        # medido no puede encabezar nada (y la plantilla formatea su puntaje).
        lider = next((f for f in r["filas"] if f["suficiente"] and f["puntaje"] is not None), None)
        if not lider:
            return None
        return {
            "r": r,
            "lider": lider,
            "tallas": self.por_talla(empacadora, lider["proveedor"]),
            # Los que vienen detrás, para que el titular tenga contexto: un
            # 72 % solo impresiona al lado de un 61 %.
            "resto": [f for f in r["filas"]
                      if f is not lider and f["rendimiento"] is not None][:3],
        }

    def dashboard_para(self, partner):
        """El tablero del líder para el socio de la petición, con la MISMA
        regla de acceso que /marketplace/suppliers: perfil activo que emite
        listas de precios (empacadora) y cuenta aprobada. Si no, None."""
        if not partner:
            return None
        partner = partner.sudo()
        if not partner._shrimp_can("issue_price_lists") or not partner.shrimp_is_operational():
            return None
        return self.dashboard_empacadora(partner)

    # ==================================================================
    # El mismo cálculo, leído desde el otro lado del mostrador
    # ==================================================================
    # Todo lo de arriba responde a "¿a quién le compro?". Lo de abajo responde
    # a "¿qué puedo demostrar que rindo?", que es la misma cuenta cambiando el
    # eje de agrupación: por vendedor en vez de por comprador.
    #
    # Se reutiliza _fila() tal cual —no una copia adaptada— precisamente
    # porque el valor de esta pantalla es que el número que la camaronera
    # enseña sea el MISMO que la empacadora tiene en su ranking. Dos cálculos
    # del mismo rendimiento que se desincronizan convierten un argumento de
    # venta en una discusión.

    def historial(self, camaronera):
        """La trayectoria verificada de una camaronera, en sus propias manos.

        Agrupa por vendedor y no por comprador: a la camaronera no le sirve
        saber cómo rindió para una planta concreta —eso ya lo sabe la planta—
        sino cómo rinde en general, que es lo que puede poner por delante al
        ofrecer un lote a una empacadora con la que nunca ha trabajado.

        Cuenta también cuántos compradores y cuántos verificadores distintos
        hay detrás: un 71 % medido por tres verificadores en dos plantas vale
        como argumento; el mismo 71 % medido siempre por el mismo verificador
        de la misma planta es un dato bueno pero más discutible, y quien lo
        va a leer tiene derecho a distinguirlos.
        """
        V = self.env["shrimp.verification"].sudo()

        # Mismo recorte que el ranking: scope adulto y solo con veredicto. Si
        # aquí entrara el borrador, la camaronera vería una media que después
        # cambia sola, y peor todavía: distinta de la que ve su comprador.
        base = [("seller_partner_id", "=", camaronera.id), ("scope", "=", "adult")]
        verificaciones = V.search(
            base + [("state", "in", list(self.ESTADOS_VEREDICTO))],
            order="create_date desc")

        # _fila divide entre el número de lotes para el cumplimiento: sin
        # lotes no hay fila que calcular, y la pantalla ya tiene que tratar
        # ese caso aparte de todos modos.
        params = self._params()
        fila = self._fila(camaronera, verificaciones, params) if verificaciones else None
        detalles = fila["detalles"] if fila else []

        # Metabisulfito y sabor se cuentan sobre lo MEDIDO, no sobre el total
        # de lotes. Un lote sin prueba de sabor no es un lote que la aprobó:
        # meterlo en el denominador inflaría el cumplimiento, y meterlo en el
        # numerador de los fallos lo hundiría. Queda fuera y se dice cuántos.
        sabor_medidos = [d for d in detalles if d["sabor"]]
        meta_medidos = [d for d in detalles
                        if d["metabisulfito_res"] in ("pass", "fail")]

        lotes = fila["lotes"] if fila else 0
        return {
            "fila": fila,
            "lotes": lotes,
            "umbral": params["umbral"],
            "suficiente": bool(fila) and fila["suficiente"],
            "faltan": max(0, params["umbral"] - lotes),
            "compradores": len({
                v.buyer_partner_id.id for v in verificaciones if v.buyer_partner_id}),
            "verificadores": len({
                v.verifier_partner_id.id for v in verificaciones
                if v.verifier_partner_id}),
            "sabor_n": len(sabor_medidos),
            "sabor_ok": len([d for d in sabor_medidos if d["sabor"] != "rejected"]),
            "metabisulfito_n": len(meta_medidos),
            "metabisulfito_ok": len(
                [d for d in meta_medidos if d["metabisulfito_res"] == "pass"]),
            "en_curso": V.search_count(
                base + [("state", "in", list(self.ESTADOS_EN_CURSO))]),
            "pesos": self._pesos_pct(params["pesos"]),
        }

    # ------------------------------------------------------------------
    # Lo único del historial que puede leer un tercero.
    #
    # Lista blanca y no lista negra a propósito: el día que _fila() gane una
    # clave nueva, lo que pase por defecto tiene que ser que NO se publique.
    # Fuera quedan 'detalles' (el lote a lote, con referencias de verificación
    # y los motivos de cada incumplimiento) y cualquier rastro de quién
    # compró: el comprador de un lote es información comercial de las dos
    # partes, y esta pantalla la mira cualquiera que abra el anuncio.
    CAMPOS_PUBLICOS = (
        "lotes", "suficiente", "rendimiento", "rendimiento_n",
        "rendimiento_min", "rendimiento_max", "clase_a", "clase_a_n",
        "cumplimiento", "incumplidos", "metabisulfito", "metabisulfito_fail",
        "sabor_rechazos", "lb_verificadas", "ultima",
    )
    CAMPOS_PUBLICOS_HIST = (
        "umbral", "faltan", "compradores", "verificadores",
        "sabor_n", "sabor_ok", "metabisulfito_n", "metabisulfito_ok",
    )

    def resumen_publico(self, vendedor):
        """El aval del vendedor, para enseñarlo en el anuncio de su lote.

        Devuelve {} cuando no hay nada verificado —un vendedor de larva, o una
        camaronera que todavía no ha pasado por planta—, para que la ficha del
        lote pueda callarse en vez de mostrar un bloque vacío.

        Lo que NO se recorta es la muestra: 'lotes' y 'suficiente' viajan
        siempre, porque el único uso deshonesto de esta caja sería enseñar un
        promedio sin decir de cuántos lotes sale.
        """
        # Un lote sin vendedor no debe acabar consultando por
        # seller_partner_id = False: ese dominio no devuelve "nada", devuelve
        # las verificaciones huérfanas, que son de cualquiera.
        if not vendedor:
            return {}

        h = self.historial(vendedor)
        if not h["fila"]:
            return {}
        resumen = {clave: h["fila"][clave] for clave in self.CAMPOS_PUBLICOS}
        resumen.update({clave: h[clave] for clave in self.CAMPOS_PUBLICOS_HIST})
        return resumen
