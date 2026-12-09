"""El pedido de camarón: la empacadora pide, las camaroneras que ella elige responden.

Es el camino inverso a la reserva anticipada. En la reserva la camaronera
ofrece una cosecha y la empacadora se compromete; aquí la empacadora dice qué
necesita (talla, gramaje, libras, precio, pago, fecha) y lo manda solo a quien
ella elige. Lo pidió Ecuamarisco: algo rápido y práctico, que llegue por
WhatsApp y se conteste en un toque.

Piezas:
  * shrimp.pedido            — lo que pide la empacadora.
  * shrimp.pedido.invitacion — a quién se lo mandó, con un enlace secreto para
                               responder sin usuario ni clave.
  * shrimp.pedido.respuesta  — acepto / contraoferta / no tengo; si se
                               adjudica, lleva la compra y el pago.
  * shrimp.pedido.evento     — el historial que se ve en el tablero.

Una adjudicación se vuelve una compra NORMAL de la plataforma: nace un lote de
la camaronera con lo pactado y se compra con verificación DECLARADA por las
partes (sin verificadora externa, sin honorario). Así la liquidación de
planta, el despacho, la trazabilidad y la comisión del vendedor salen por los
caminos de siempre y no queda una contabilidad paralela.

El dinero no pasa por la plataforma: la empacadora paga como siempre y sube el
comprobante; la camaronera confirma que lo recibió. Lo que la plataforma
aporta es la fecha de vencimiento, los recordatorios y el historial de
cumplimiento de pago de cada empacadora.

Ningún método público con efectos se puede llamar por RPC (@api.private): el
portal entra por los controladores, que comprueban quién es cada uno antes de
pasar a sudo. Es la regla del proyecto desde la auditoría de oct-2026.
"""

import re
import secrets
from datetime import timedelta
from urllib.parse import quote

from odoo import SUPERUSER_ID, api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_compare, float_round

from odoo.addons.shrimp_marketplace.models.shrimp_selection import PRESENTATIONS

ESTADOS = [
    ("draft", "Borrador"),
    ("open", "Abierto"),
    ("closed", "Cerrado"),
    ("expired", "Vencido"),
    ("cancelled", "Cancelado"),
]

# Margen para comparar libras (los formularios mandan decimales).
EPS = 0.01


def _lb(valor):
    return "{:,.0f}".format(valor or 0.0)


def _dinero(valor):
    return "{:,.2f}".format(valor or 0.0)


def hora_local(dt, formato="%d/%m/%Y %H:%M"):
    """Fecha y hora en Ecuador. Los avisos salen desde el cron o desde usuarios
    públicos, que no tienen zona horaria: se fija la de Guayaquil."""
    if not dt:
        return ""
    import pytz
    return pytz.utc.localize(dt).astimezone(pytz.timezone("America/Guayaquil")).strftime(formato)


def telefono_whatsapp(socio):
    """El número del socio en el formato que pide wa.me (593 + número sin 0).

    Se prueba primero el celular y después el teléfono. Un fijo de Guayaquil
    (04-...) no tiene WhatsApp: se descarta en vez de armar un enlace roto.
    """
    if not socio:
        return ""
    candidatos = []
    for campo in ("mobile", "phone", "farm_telefono"):
        if campo in socio._fields and socio[campo]:
            candidatos.append(socio[campo])
    for crudo in candidatos:
        n = re.sub(r"\D", "", crudo or "")
        if n.startswith("593") and len(n) == 12 and n[3] == "9":
            return n
        if n.startswith("09") and len(n) == 10:
            return "593" + n[1:]
        if n.startswith("9") and len(n) == 9:
            return "593" + n
    return ""


class ShrimpPedido(models.Model):
    _name = "shrimp.pedido"
    _description = "Pedido de camarón de una empacadora"
    _inherit = ["mail.thread", "shrimp.uuid.mixin", "shrimp.notify.mixin"]
    _order = "create_date desc, id desc"

    name = fields.Char(string="Referencia", readonly=True, copy=False, default="/")
    packer_partner_id = fields.Many2one(
        "res.partner", string="Empacadora", required=True, index=True, ondelete="restrict")
    state = fields.Selection(ESTADOS, string="Estado", default="draft", required=True,
                             index=True, tracking=True)

    # --- lo que se pide
    presentation = fields.Selection(PRESENTATIONS, string="Presentación", required=True,
                                    default="entero")
    size_grade_id = fields.Many2one("shrimp.size.grade", string="Talla", required=True,
                                    ondelete="restrict")
    grams_min = fields.Float(string="Gramaje desde (g)")
    grams_max = fields.Float(string="Gramaje hasta (g)")
    qty_lb = fields.Float(string="Libras que necesita", required=True)
    min_lb = fields.Float(string="Mínimo por camaronera (lb)",
                          help="Ofertas por debajo de esto no se aceptan. 0 = sin mínimo.")
    price_per_lb = fields.Float(string="Precio por libra (USD)", required=True)

    # --- pago (fuera de la plataforma; aquí solo se pacta y se sigue)
    payment_days = fields.Integer(string="Días de pago", default=8,
                                  help="Días desde la entrega en planta.")
    advance_pct = fields.Float(string="Anticipo (%)", default=0.0)
    payment_notes = fields.Char(string="Notas de pago")

    # --- entrega
    delivery_from = fields.Date(string="Entrega desde", required=True)
    delivery_to = fields.Date(string="Entrega hasta")
    delivery_place = fields.Char(string="Lugar de entrega")
    transport = fields.Selection([("packer", "Pone el camión la empacadora"),
                                  ("farmer", "Pone el camión la camaronera")],
                                 string="Transporte", default="packer", required=True)
    quality_notes = fields.Text(string="Condiciones de calidad")

    # --- reglas del pedido
    deadline = fields.Datetime(string="Responder hasta", required=True)
    allow_counter = fields.Boolean(string="Aceptar contraofertas", default=True)
    auto_assign = fields.Boolean(
        string="Asignar solo al que acepta",
        help="Cada «acepto» al precio del pedido se adjudica en el acto, por orden de "
             "llegada, hasta completar las libras. Las contraofertas siempre las decide "
             "la empacadora.")

    invitacion_ids = fields.One2many("shrimp.pedido.invitacion", "pedido_id", string="Invitadas")
    respuesta_ids = fields.One2many("shrimp.pedido.respuesta", "pedido_id", string="Respuestas")
    evento_ids = fields.One2many("shrimp.pedido.evento", "pedido_id", string="Historial")

    published_date = fields.Datetime(string="Publicado", readonly=True, copy=False)
    closed_date = fields.Datetime(string="Cerrado", readonly=True, copy=False)

    awarded_lb = fields.Float(string="Libras adjudicadas", compute="_compute_cobertura")
    remaining_lb = fields.Float(string="Libras por cubrir", compute="_compute_cobertura")
    coverage_pct = fields.Float(string="Cobertura (%)", compute="_compute_cobertura")
    awarded_amount = fields.Float(string="Monto adjudicado", compute="_compute_cobertura")

    @api.depends("qty_lb", "respuesta_ids.awarded_lb", "respuesta_ids.state",
                 "respuesta_ids.awarded_amount")
    def _compute_cobertura(self):
        for rec in self:
            adj = rec.respuesta_ids.filtered(lambda r: r.state == "awarded")
            rec.awarded_lb = sum(adj.mapped("awarded_lb"))
            rec.awarded_amount = sum(adj.mapped("awarded_amount"))
            rec.remaining_lb = max(0.0, (rec.qty_lb or 0.0) - rec.awarded_lb)
            rec.coverage_pct = (100.0 * rec.awarded_lb / rec.qty_lb) if rec.qty_lb else 0.0

    # ------------------------------------------------------------------ texto
    def resumen(self):
        """Una línea que se entiende sola: va en el correo, en WhatsApp y en el tablero."""
        self.ensure_one()
        partes = [_("%(lb)s lb de camarón %(pres)s %(talla)s") % {
            "lb": _lb(self.qty_lb),
            "pres": dict(PRESENTATIONS).get(self.presentation, "").lower(),
            "talla": self.size_grade_id.name or ""}]
        if self.grams_min or self.grams_max:
            if self.grams_min and self.grams_max:
                partes.append(_("de %s a %s g") % ("{:g}".format(self.grams_min), "{:g}".format(self.grams_max)))
            else:
                partes.append("%s g" % "{:g}".format(self.grams_min or self.grams_max))
        partes.append(_("a $%s/lb") % "{:.2f}".format(self.price_per_lb))
        return " ".join(partes)

    def condiciones_pago(self):
        self.ensure_one()
        txt = _("Pago a %s días de la entrega") % (self.payment_days or 0)
        if self.advance_pct:
            # Sin el signo de porcentaje: el texto viaja por el contexto de QWeb y de
            # las plantillas de correo, y en Odoo 19 un «%» suelto revienta el render.
            txt = _("Anticipo del %(anticipo)s por ciento; saldo a %(dias)s días de la entrega") % {
                "anticipo": "{:g}".format(self.advance_pct), "dias": self.payment_days or 0}
        if self.payment_notes:
            txt += " · " + self.payment_notes
        return txt

    def entrega_texto(self):
        self.ensure_one()
        desde = self.delivery_from and self.delivery_from.strftime("%d/%m/%Y") or ""
        if self.delivery_to and self.delivery_to != self.delivery_from:
            return _("del %s al %s") % (desde, self.delivery_to.strftime("%d/%m/%Y"))
        return _("el %s") % desde

    # ------------------------------------------------------------------ reglas
    @api.constrains("qty_lb", "price_per_lb", "min_lb", "grams_min", "grams_max",
                    "advance_pct", "payment_days", "delivery_from", "delivery_to",
                    "size_grade_id", "presentation")
    def _check_pedido(self):
        for rec in self:
            if rec.qty_lb <= 0:
                raise ValidationError(_("Indica cuántas libras necesitas."))
            if rec.price_per_lb <= 0:
                raise ValidationError(_("Indica el precio por libra que pagas."))
            if rec.min_lb < 0 or rec.min_lb > rec.qty_lb:
                raise ValidationError(_("El mínimo por camaronera tiene que estar entre 0 y el total pedido."))
            if rec.grams_min < 0 or rec.grams_max < 0 or (
                    rec.grams_min and rec.grams_max and rec.grams_max < rec.grams_min):
                raise ValidationError(_("El gramaje «hasta» no puede ser menor que el «desde»."))
            if not (0 <= rec.advance_pct <= 100):
                raise ValidationError(_("El anticipo es un porcentaje entre 0 y 100."))
            if rec.payment_days < 0:
                raise ValidationError(_("Los días de pago no pueden ser negativos."))
            if rec.delivery_to and rec.delivery_from and rec.delivery_to < rec.delivery_from:
                raise ValidationError(_("La fecha «entrega hasta» es anterior a «entrega desde»."))
            if rec.size_grade_id and rec.presentation and rec.size_grade_id.presentation != rec.presentation:
                raise ValidationError(_("La talla no corresponde a la presentación elegida."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", "/") == "/":
                vals["name"] = self.env["ir.sequence"].sudo().next_by_code("shrimp.pedido") or "/"
        return super().create(vals_list)

    def _check_empacadora(self, actor):
        if not actor or actor != self.packer_partner_id:
            raise AccessError(_("Solo la empacadora que hizo el pedido puede hacer esto."))

    # ------------------------------------------------------------------ historial
    def _evento(self, texto, actor=None, tipo="info", respuesta=None, solo_empacadora=False):
        self.ensure_one()
        self.env["shrimp.pedido.evento"].sudo().create({
            "pedido_id": self.id, "text": texto, "kind": tipo,
            "partner_id": actor.id if actor else False,
            "respuesta_id": respuesta.id if respuesta else False,
            "farmer_partner_id": respuesta.farmer_partner_id.id if respuesta else False,
            "private": solo_empacadora,
        })

    # ------------------------------------------------------------------ avisos
    def _url(self, ruta):
        return (self.get_base_url() or "").rstrip("/") + ruta

    def _avisar(self, socio, asunto, titulo, lineas, boton_url=None, boton_texto=None):
        """Correo con la plantilla común. Devuelve True si salió."""
        self.ensure_one()
        correo = (socio.email or "").strip()
        if not correo:
            return False
        return self._send_template("shrimp_pedido.mail_template_pedido_aviso", correo, {
            "asunto": asunto, "titulo": titulo, "lineas": lineas,
            "boton_url": boton_url, "boton_texto": boton_texto,
            "destinatario": socio.name or "",
        })

    # ------------------------------------------------------------------ publicar
    @api.private
    def action_publicar(self, actor, camaroneras):
        """Abre el pedido y avisa a las camaroneras elegidas."""
        self.ensure_one()
        self._check_empacadora(actor)
        if self.state != "draft":
            raise ValidationError(_("Este pedido ya se publicó."))
        if not actor._shrimp_has_role("empacadora"):
            raise AccessError(_("Los pedidos de camarón los publica una empacadora."))
        camaroneras = camaroneras.filtered(lambda p: p._shrimp_has_role("camaronera") and p != actor)
        if not camaroneras:
            raise ValidationError(_("Elige al menos una camaronera a la que mandar el pedido."))
        if not self.deadline or self.deadline <= fields.Datetime.now():
            raise ValidationError(_("La hora límite para responder tiene que ser futura."))
        Inv = self.env["shrimp.pedido.invitacion"].sudo()
        invitaciones = Inv.create([{"pedido_id": self.id, "partner_id": p.id} for p in camaroneras])
        self.write({"state": "open", "published_date": fields.Datetime.now()})
        self._evento(_("Pedido publicado y enviado a %s camaronera(s): %s.") % (
            len(camaroneras), ", ".join(camaroneras.mapped("name"))), actor, "publicado")
        enviados, sin_correo = [], []
        for inv in invitaciones:
            (enviados if inv._avisar_invitacion() else sin_correo).append(inv.partner_id.name)
        if enviados:
            self._evento(_("Aviso por correo enviado a: %s.") % ", ".join(enviados), None, "correo",
                         solo_empacadora=True)
        if sin_correo:
            self._evento(_("No se pudo enviar el correo a: %s. Use el botón de WhatsApp.") %
                         ", ".join(sin_correo), None, "alerta", solo_empacadora=True)
        return invitaciones

    @api.private
    def action_cerrar(self, actor, motivo=None):
        self.ensure_one()
        self._check_empacadora(actor)
        if self.state != "open":
            raise ValidationError(_("Solo se cierra un pedido abierto."))
        self._cerrar(_("Pedido cerrado por la empacadora.") + (" " + motivo if motivo else ""), actor)
        return True

    @api.private
    def action_cancelar(self, actor, motivo=None):
        self.ensure_one()
        self._check_empacadora(actor)
        if self.state not in ("draft", "open"):
            raise ValidationError(_("Este pedido ya no está activo."))
        if self.respuesta_ids.filtered(lambda r: r.state == "awarded"):
            raise ValidationError(_(
                "Ya hay libras adjudicadas: en vez de cancelar, cierra el pedido. Las compras "
                "adjudicadas siguen su curso (o se cancelan una por una desde Mis compras)."))
        self.write({"state": "cancelled", "closed_date": fields.Datetime.now()})
        self._evento(_("Pedido cancelado.") + (" " + motivo if motivo else ""), actor, "cancelado")
        for r in self.respuesta_ids.filtered(lambda r: r.state == "pending"):
            r.state = "declined"
        for inv in self.invitacion_ids:
            self._avisar(inv.partner_id, _("Pedido %s cancelado") % self.name,
                         _("La empacadora canceló el pedido"),
                         [self.resumen(), _("Ya no hace falta que respondas.")])
        return True

    def _cerrar(self, texto, actor=None, estado="closed"):
        """Cierra y avisa a quien quedó con una respuesta sin adjudicar."""
        self.write({"state": estado, "closed_date": fields.Datetime.now()})
        self._evento(texto, actor, "cerrado")
        for r in self.respuesta_ids.filtered(lambda r: r.state == "pending"):
            r.state = "declined"
            self._avisar(r.farmer_partner_id, _("Pedido %s completado") % self.name,
                         _("El pedido ya se completó"),
                         [self.resumen(),
                          _("La empacadora ya cubrió las libras que necesitaba. Gracias por responder.")])
            self._evento(_("Se avisó a %s que el pedido se completó.") % r.farmer_partner_id.name,
                         None, "correo", respuesta=r, solo_empacadora=True)
        # Las invitadas que no contestaron también se enteran: así no responden en vano.
        respondieron = self.respuesta_ids.mapped("farmer_partner_id")
        for inv in self.invitacion_ids.filtered(lambda i: i.partner_id not in respondieron):
            self._avisar(inv.partner_id, _("Pedido %s cerrado") % self.name,
                         _("Este pedido ya se cerró"), [self.resumen()])

    @api.model
    def _cron_vencer(self):
        """Pedidos abiertos cuya hora límite ya pasó."""
        vencidos = self.search([("state", "=", "open"), ("deadline", "<", fields.Datetime.now())])
        for p in vencidos:
            estado = "closed" if p.awarded_lb else "expired"
            p._cerrar(_("Se cumplió la hora límite para responder."), None, estado)
            p._avisar(p.packer_partner_id, _("Pedido %s: se cumplió el plazo") % p.name,
                      _("Tu pedido se cerró por tiempo"),
                      [p.resumen(), _("Adjudicado: %s de %s lb.") % (_lb(p.awarded_lb), _lb(p.qty_lb))],
                      p._url("/packer/pedidos/%s" % p.uuid_ref), _("Ver el tablero"))
        return True


class ShrimpPedidoInvitacion(models.Model):
    _name = "shrimp.pedido.invitacion"
    _description = "Camaronera invitada a un pedido"
    _inherit = ["shrimp.uuid.mixin"]
    _order = "id"

    pedido_id = fields.Many2one("shrimp.pedido", required=True, ondelete="cascade", index=True)
    partner_id = fields.Many2one("res.partner", string="Camaronera", required=True, index=True)
    token = fields.Char(string="Enlace secreto", required=True, copy=False, index=True,
                        default=lambda self: secrets.token_urlsafe(24))
    seen_date = fields.Datetime(string="Abrió el enlace")
    email_sent = fields.Boolean(string="Correo enviado")
    whatsapp_date = fields.Datetime(string="WhatsApp enviado")

    _token_unique = models.Constraint("unique(token)", "El enlace del pedido debe ser único.")
    _una_por_pedido = models.Constraint("unique(pedido_id, partner_id)",
                                        "Esa camaronera ya está invitada a este pedido.")

    def url_respuesta(self):
        self.ensure_one()
        return self.pedido_id._url("/pedido/%s" % self.token)

    def telefono(self):
        self.ensure_one()
        return telefono_whatsapp(self.partner_id)

    def mensaje_whatsapp(self):
        self.ensure_one()
        p = self.pedido_id
        return _(
            "Hola %(nombre)s 👋\n*%(emp)s* necesita *%(resumen)s*.\n"
            "Entrega %(entrega)s. %(pago)s.\n"
            "Responda antes del %(limite)s, en un toque:\n%(url)s"
        ) % {
            "nombre": self.partner_id.name or "", "emp": p.packer_partner_id.name or "",
            "resumen": p.resumen(), "entrega": p.entrega_texto(), "pago": p.condiciones_pago(),
            "limite": hora_local(p.deadline, "%d/%m %H:%M"), "url": self.url_respuesta(),
        }

    def url_whatsapp(self):
        """Enlace que abre WhatsApp con el mensaje escrito para esta camaronera."""
        self.ensure_one()
        numero = self.telefono()
        texto = quote(self.mensaje_whatsapp())
        return "https://wa.me/%s?text=%s" % (numero, texto) if numero else \
            "https://wa.me/?text=%s" % texto

    def estado_texto(self):
        self.ensure_one()
        r = self.respuesta_actual()
        if r:
            return dict(r._fields["kind"].selection).get(r.kind)
        return _("Vio el pedido") if self.seen_date else _("Sin abrir")

    def respuesta_actual(self):
        self.ensure_one()
        return self.pedido_id.respuesta_ids.filtered(
            lambda r: r.farmer_partner_id == self.partner_id and r.state != "replaced"
        ).sorted("id")[-1:]

    def _avisar_invitacion(self):
        self.ensure_one()
        p = self.pedido_id
        ok = p._avisar(
            self.partner_id, _("%s necesita camarón: %s") % (p.packer_partner_id.name, p.resumen()),
            _("Pedido de camarón de %s") % p.packer_partner_id.name,
            [p.resumen(), _("Entrega %s.") % p.entrega_texto(), p.condiciones_pago() + ".",
             _("Responda antes del %s.") % hora_local(p.deadline)],
            self.url_respuesta(), _("Responder en un toque"))
        self.email_sent = bool(ok)
        return ok

    @api.private
    def marcar_visto(self):
        for inv in self.filtered(lambda i: not i.seen_date):
            inv.seen_date = fields.Datetime.now()
            inv.pedido_id._evento(_("%s abrió el pedido.") % inv.partner_id.name, inv.partner_id,
                                  "visto", solo_empacadora=True)

    @api.private
    def responder(self, kind, qty=0.0, price=0.0, delivery_date=None, note=None):
        """La respuesta de la camaronera. Reemplaza su respuesta anterior mientras
        no esté adjudicada: puede cambiar de idea hasta que la empacadora decida."""
        self.ensure_one()
        p = self.pedido_id
        if p.state != "open":
            raise ValidationError(_("Este pedido ya no recibe respuestas."))
        if p.deadline and p.deadline < fields.Datetime.now():
            raise ValidationError(_("Se cumplió la hora límite para responder."))
        if kind not in ("accept", "counter", "none"):
            raise ValidationError(_("Respuesta no válida."))
        anterior = self.respuesta_actual()
        if anterior and anterior.state == "awarded":
            raise ValidationError(_("Tu oferta ya fue adjudicada: para cambiarla habla con la empacadora."))
        qty = float(qty or 0.0)
        price = float(price or 0.0)
        if kind in ("accept", "counter"):
            if qty <= 0:
                raise ValidationError(_("Indica cuántas libras puedes entregar."))
            if p.min_lb and qty + EPS < p.min_lb:
                raise ValidationError(_("El pedido pide al menos %s lb por camaronera.") % _lb(p.min_lb))
            if qty > p.qty_lb + EPS:
                raise ValidationError(_("El pedido es de %s lb: no puedes ofrecer más.") % _lb(p.qty_lb))
        if kind == "counter":
            if not p.allow_counter:
                raise ValidationError(_("Este pedido no acepta contraofertas."))
            if price <= 0:
                raise ValidationError(_("Indica el precio por libra que propones."))
        else:
            price = p.price_per_lb if kind == "accept" else 0.0
        if anterior and anterior.state == "pending":
            anterior.state = "replaced"
        r = self.env["shrimp.pedido.respuesta"].sudo().create({
            "pedido_id": p.id, "invitacion_id": self.id, "farmer_partner_id": self.partner_id.id,
            "kind": kind, "qty_lb": qty if kind != "none" else 0.0, "price_per_lb": price,
            "delivery_date": delivery_date or False, "note": (note or "").strip() or False,
            "state": "pending" if kind != "none" else "declined",
        })
        self.marcar_visto()
        quien = self.partner_id.name
        if kind == "accept":
            texto = _("%s acepta: %s lb a $%s/lb.") % (quien, _lb(qty), "{:.2f}".format(price))
        elif kind == "counter":
            texto = _("%s contraoferta: %s lb a $%s/lb.") % (quien, _lb(qty), "{:.2f}".format(price))
        else:
            texto = _("%s respondió que no tiene camarón para este pedido.") % quien
        if r.delivery_date:
            texto += " " + _("Entrega: %s.") % r.delivery_date.strftime("%d/%m/%Y")
        if r.note:
            texto += " " + _("Nota: %s") % r.note
        p._evento(texto, self.partner_id, "respuesta", respuesta=r)
        if kind == "accept" and p.auto_assign:
            r._adjudicar(min(qty, p.remaining_lb), automatica=True)
        elif kind != "none":
            p._avisar(p.packer_partner_id, _("Pedido %s: %s respondió") % (p.name, quien),
                      _("Nueva respuesta a tu pedido"), [texto, p.resumen()],
                      p._url("/packer/pedidos/%s" % p.uuid_ref), _("Ver el tablero"))
        return r


class ShrimpPedidoRespuesta(models.Model):
    _name = "shrimp.pedido.respuesta"
    _description = "Respuesta de una camaronera a un pedido"
    _inherit = ["shrimp.uuid.mixin"]
    _order = "id"

    pedido_id = fields.Many2one("shrimp.pedido", required=True, ondelete="cascade", index=True)
    invitacion_id = fields.Many2one("shrimp.pedido.invitacion", ondelete="cascade")
    farmer_partner_id = fields.Many2one("res.partner", string="Camaronera", required=True, index=True)
    kind = fields.Selection([("accept", "Acepta"), ("counter", "Contraoferta"), ("none", "No tiene")],
                            string="Respuesta", required=True)
    qty_lb = fields.Float(string="Libras ofrecidas")
    price_per_lb = fields.Float(string="Precio por libra")
    delivery_date = fields.Date(string="Puede entregar el")
    note = fields.Char(string="Nota")
    state = fields.Selection([("pending", "Por decidir"), ("awarded", "Adjudicada"),
                              ("rejected", "No aceptada"), ("declined", "Sin adjudicar"),
                              ("replaced", "Reemplazada")],
                             string="Estado", default="pending", required=True, index=True)

    awarded_lb = fields.Float(string="Libras adjudicadas")
    awarded_price = fields.Float(string="Precio adjudicado")
    awarded_amount = fields.Float(string="Monto", compute="_compute_monto", store=True)
    awarded_date = fields.Datetime(string="Adjudicada el")
    product_id = fields.Many2one("shrimp.product", string="Lote", readonly=True)
    transaction_id = fields.Many2one("shrimp.transaction", string="Compra", readonly=True)

    # --- pago
    payment_due_date = fields.Date(string="Vence el pago")
    advance_amount = fields.Float(string="Anticipo")
    payment_state = fields.Selection([("pending", "Por pagar"), ("declared", "Pago registrado"),
                                      ("confirmed", "Pago confirmado")],
                                     string="Pago", default="pending")
    payment_date = fields.Date(string="Fecha de pago")
    payment_amount = fields.Float(string="Monto pagado")
    payment_ref = fields.Char(string="Referencia del pago")
    payment_proof_id = fields.Many2one("ir.attachment", string="Comprobante", readonly=True)
    payment_confirmed_date = fields.Datetime(string="Confirmado el")
    reminder_sent = fields.Boolean(copy=False)
    overdue_sent = fields.Boolean(copy=False)

    @api.depends("awarded_lb", "awarded_price")
    def _compute_monto(self):
        for r in self:
            r.awarded_amount = (r.awarded_lb or 0.0) * (r.awarded_price or 0.0)

    def url_liquidacion(self):
        """La liquidación de planta (informe declarado por las partes) de la compra.
        La carga la empacadora y la confirma la camaronera, cada una con su usuario."""
        self.ensure_one()
        ver = self.env["shrimp.verification"].sudo().search(
            [("transaction_id", "=", self.transaction_id.id)], order="id desc", limit=1) \
            if self.transaction_id else None
        return "/marketplace/verifications/%s/declare" % ver.uuid_ref if ver else ""

    def es_vencido(self):
        self.ensure_one()
        return bool(self.state == "awarded" and self.payment_state == "pending" and self.payment_due_date
                    and self.payment_due_date < fields.Date.context_today(self))

    # ------------------------------------------------------------------ adjudicar
    @api.private
    def action_adjudicar(self, actor, lb=None):
        self.ensure_one()
        self.pedido_id._check_empacadora(actor)
        return self._adjudicar(lb, actor=actor)

    def _adjudicar(self, lb=None, actor=None, automatica=False):
        """Convierte la oferta en una compra de la plataforma."""
        self.ensure_one()
        p = self.pedido_id
        if p.state != "open":
            raise ValidationError(_("El pedido ya no está abierto."))
        if self.state != "pending" or self.kind == "none":
            raise ValidationError(_("Esta respuesta ya no se puede adjudicar."))
        lb = float(lb if lb not in (None, "") else min(self.qty_lb, p.remaining_lb))
        if lb <= 0:
            raise ValidationError(_("Las libras a adjudicar tienen que ser mayores que cero."))
        if lb > self.qty_lb + EPS:
            raise ValidationError(_("%s ofreció %s lb: no puedes adjudicarle más.") % (
                self.farmer_partner_id.name, _lb(self.qty_lb)))
        if lb > p.remaining_lb + EPS:
            raise ValidationError(_("Solo quedan %s lb por cubrir.") % _lb(p.remaining_lb))
        lb = float_round(lb, precision_digits=2)
        precio = self.price_per_lb if self.kind == "counter" else p.price_per_lb
        entrega = self.delivery_date or p.delivery_from

        engorde = self.env.ref("shrimp_marketplace.shrimp_stage_engorde", raise_if_not_found=False)
        gramos = (p.grams_min + p.grams_max) / 2.0 if (p.grams_min and p.grams_max) else (p.grams_min or p.grams_max)
        # El lote es de la camaronera pero lo crea la plataforma: quien dispara la
        # adjudicación es la empacadora (o el usuario público, si la camaronera
        # aceptó desde su enlace con asignación automática), y la alta de
        # productos desde el portal solo admite lotes a nombre propio. Se crea
        # como superusuario, ya comprobado quién decide (action_adjudicar).
        lote = self.env["shrimp.product"].with_user(SUPERUSER_ID).sudo().create({
            "name": _("%(talla)s %(pres)s · pedido %(ref)s de %(emp)s") % {
                "talla": p.size_grade_id.name, "pres": dict(PRESENTATIONS).get(p.presentation, ""),
                "ref": p.name, "emp": p.packer_partner_id.name},
            "seller_partner_id": self.farmer_partner_id.id,
            "seller_role": "camaronera",
            "stage_id": engorde.id if engorde else False,
            "initial_qty": lb,
            "presentation": p.presentation,
            "size_grade_id": p.size_grade_id.id,
            "avg_size_mg": (gramos or 0.0) * 1000.0,
            "price": precio,
            "expected_delivery_date": entrega,
            "location": self.farmer_partner_id.farm_ubicacion if "farm_ubicacion" in self.farmer_partner_id._fields else False,
            "traceability_notes": _("Lote nacido del pedido de camarón %s.") % p.name,
            "state": "published",
            "published_date": fields.Datetime.now(),
        })
        # La compra se abre como siempre, con verificación declarada por las partes:
        # la empacadora registra su liquidación de planta y la camaronera la confirma.
        producto = lote.with_env(self.env).sudo().with_context(shrimp_buyer_role="empacadora")
        resultado = producto.start_verified_purchase(
            p.packer_partner_id, lb, None, mode="declared", declared_vals={"declared_source": "self"})
        tx = resultado["transaction"]
        monto = lb * precio
        self.write({
            "state": "awarded", "awarded_lb": lb, "awarded_price": precio,
            "awarded_date": fields.Datetime.now(), "product_id": lote.id, "transaction_id": tx.id,
            "payment_due_date": entrega + timedelta(days=p.payment_days or 0),
            "advance_amount": monto * (p.advance_pct or 0.0) / 100.0,
        })
        texto = _("Adjudicado a %(cam)s: %(lb)s lb a $%(precio)s/lb ($%(monto)s). Compra %(tx)s.") % {
            "cam": self.farmer_partner_id.name, "lb": _lb(lb), "precio": "{:.2f}".format(precio),
            "monto": _dinero(monto), "tx": tx.name or ""}
        if automatica:
            texto = _("Asignación automática. ") + texto
        p._evento(texto, actor, "adjudicado", respuesta=self)
        lineas = [
            _("%s lb de camarón %s %s a $%s/lb: total $%s.") % (
                _lb(lb), dict(PRESENTATIONS).get(p.presentation, "").lower(), p.size_grade_id.name,
                "{:.2f}".format(precio), _dinero(monto)),
            _("Entrega en planta: %s.") % entrega.strftime("%d/%m/%Y"),
            p.condiciones_pago() + ".",
            _("En la planta se registrará la liquidación (peso, basura y clases) y tú la confirmas."),
        ]
        p._avisar(self.farmer_partner_id, _("¡Te adjudicaron el pedido %s!") % p.name,
                  _("%s te compra %s lb") % (p.packer_partner_id.name, _lb(lb)), lineas,
                  self.invitacion_id.url_respuesta() if self.invitacion_id else None, _("Ver el pedido"))
        if automatica:
            p._avisar(p.packer_partner_id, _("Pedido %s: se adjudicaron %s lb") % (p.name, _lb(lb)),
                      _("Asignación automática"), [texto],
                      p._url("/packer/pedidos/%s" % p.uuid_ref), _("Ver el tablero"))
        if float_compare(p.remaining_lb, 0.0, precision_digits=2) <= 0:
            p._cerrar(_("Pedido completo: se cubrieron las %s lb.") % _lb(p.qty_lb))
        return tx

    @api.private
    def action_rechazar(self, actor, motivo=None):
        self.ensure_one()
        p = self.pedido_id
        p._check_empacadora(actor)
        if self.state != "pending":
            raise ValidationError(_("Esta respuesta ya no está por decidir."))
        self.state = "rejected"
        p._evento(_("Oferta de %s no aceptada.") % self.farmer_partner_id.name +
                  (" " + motivo if motivo else ""), actor, "rechazado", respuesta=self)
        p._avisar(self.farmer_partner_id, _("Pedido %s: tu oferta no fue aceptada") % p.name,
                  _("La empacadora no aceptó tu oferta"),
                  [p.resumen()] + ([_("Motivo: %s") % motivo] if motivo else []) +
                  ([_("Mientras el pedido siga abierto puedes enviar otra oferta.")] if p.state == "open" else []),
                  self.invitacion_id.url_respuesta() if self.invitacion_id else None, _("Ver el pedido"))
        return True

    # ------------------------------------------------------------------ pago
    @api.private
    def action_registrar_pago(self, actor, fecha, monto, referencia=None, archivo=None, nombre_archivo=None):
        self.ensure_one()
        p = self.pedido_id
        p._check_empacadora(actor)
        if self.state != "awarded":
            raise ValidationError(_("Solo se paga una oferta adjudicada."))
        if self.payment_state == "confirmed":
            raise ValidationError(_("La camaronera ya confirmó este pago."))
        monto = float(monto or 0.0)
        if monto <= 0:
            raise ValidationError(_("Indica el monto pagado."))
        vals = {"payment_state": "declared", "payment_date": fecha or fields.Date.context_today(self),
                "payment_amount": monto, "payment_ref": (referencia or "").strip() or False}
        if archivo:
            adj = self.env["ir.attachment"].sudo().create({
                "name": nombre_archivo or _("comprobante-%s") % (self.uuid_ref or ""),
                "datas": archivo, "res_model": self._name, "res_id": self.id})
            vals["payment_proof_id"] = adj.id
        self.write(vals)
        texto = _("Pago registrado a %s: $%s el %s.") % (
            self.farmer_partner_id.name, _dinero(monto), vals["payment_date"].strftime("%d/%m/%Y")
            if hasattr(vals["payment_date"], "strftime") else vals["payment_date"])
        if self.payment_ref:
            texto += " " + _("Referencia: %s.") % self.payment_ref
        p._evento(texto, actor, "pago", respuesta=self)
        p._avisar(self.farmer_partner_id, _("Pedido %s: %s registró tu pago") % (p.name, p.packer_partner_id.name),
                  _("Confirma que recibiste el pago"), [texto, _("Entra al pedido y confirma cuando lo veas en tu cuenta.")],
                  self.invitacion_id.url_respuesta() if self.invitacion_id else None, _("Confirmar el pago"))
        return True

    @api.private
    def action_confirmar_pago(self, actor):
        self.ensure_one()
        if actor != self.farmer_partner_id:
            raise AccessError(_("El pago lo confirma la camaronera que lo recibe."))
        if self.payment_state != "declared":
            raise ValidationError(_("Todavía no hay un pago registrado para confirmar."))
        self.write({"payment_state": "confirmed", "payment_confirmed_date": fields.Datetime.now()})
        p = self.pedido_id
        a_tiempo = not self.payment_due_date or (self.payment_date and self.payment_date <= self.payment_due_date)
        texto = _("%s confirmó que recibió el pago (%s).") % (
            self.farmer_partner_id.name, _("a tiempo") if a_tiempo else _("con atraso"))
        p._evento(texto, actor, "pago_confirmado", respuesta=self)
        p._avisar(p.packer_partner_id, _("Pedido %s: pago confirmado") % p.name, _("Pago confirmado"),
                  [texto], p._url("/packer/pedidos/%s" % p.uuid_ref), _("Ver el tablero"))
        return True

    @api.model
    def _cron_pagos(self):
        """Recordatorio un día antes del vencimiento y aviso de pago atrasado."""
        hoy = fields.Date.context_today(self)
        pendientes = self.search([("state", "=", "awarded"), ("payment_state", "=", "pending"),
                                  ("payment_due_date", "!=", False)])
        for r in pendientes:
            p = r.pedido_id
            url = p._url("/packer/pedidos/%s" % p.uuid_ref)
            if not r.reminder_sent and r.payment_due_date - timedelta(days=1) <= hoy <= r.payment_due_date:
                p._avisar(p.packer_partner_id, _("Pedido %s: vence el pago a %s") % (p.name, r.farmer_partner_id.name),
                          _("Recordatorio de pago"),
                          [_("$%s a %s vence el %s.") % (_dinero(r.awarded_amount), r.farmer_partner_id.name,
                                                         r.payment_due_date.strftime("%d/%m/%Y"))],
                          url, _("Registrar el pago"))
                r.reminder_sent = True
                p._evento(_("Recordatorio de pago enviado a la empacadora."), None, "recordatorio",
                          respuesta=r, solo_empacadora=True)
            if not r.overdue_sent and r.payment_due_date < hoy:
                p._avisar(p.packer_partner_id, _("Pedido %s: pago atrasado a %s") % (p.name, r.farmer_partner_id.name),
                          _("Pago atrasado"),
                          [_("El pago de $%s a %s venció el %s.") % (_dinero(r.awarded_amount), r.farmer_partner_id.name,
                                                                     r.payment_due_date.strftime("%d/%m/%Y"))],
                          url, _("Registrar el pago"))
                r.overdue_sent = True
                p._evento(_("El pago a %s está atrasado.") % r.farmer_partner_id.name, None, "atraso", respuesta=r)
        return True


class ShrimpPedidoEvento(models.Model):
    _name = "shrimp.pedido.evento"
    _description = "Historial de un pedido de camarón"
    _order = "create_date desc, id desc"

    pedido_id = fields.Many2one("shrimp.pedido", required=True, ondelete="cascade", index=True)
    partner_id = fields.Many2one("res.partner", string="Quién")
    respuesta_id = fields.Many2one("shrimp.pedido.respuesta", ondelete="set null")
    farmer_partner_id = fields.Many2one("res.partner", string="Camaronera relacionada", index=True)
    kind = fields.Char(string="Tipo")
    text = fields.Char(string="Qué pasó", required=True)
    private = fields.Boolean(string="Solo para la empacadora")


class ResPartnerPedido(models.Model):
    _inherit = "res.partner"

    def shrimp_pago_historial(self):
        """Cómo paga esta empacadora en los pedidos: lo que más le importa al camaronero."""
        self.ensure_one()
        R = self.env["shrimp.pedido.respuesta"].sudo()
        hechos = R.search([("pedido_id.packer_partner_id", "=", self.id), ("state", "=", "awarded"),
                           ("payment_state", "=", "confirmed")])
        a_tiempo = hechos.filtered(lambda r: not r.payment_due_date or (r.payment_date and r.payment_date <= r.payment_due_date))
        return {"pagados": len(hechos), "a_tiempo": len(a_tiempo)}
