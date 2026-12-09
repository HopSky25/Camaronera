"""Pantallas del pedido de camarón.

Dos mundos:
  * La empacadora (con sesión): crea el pedido, ve el tablero en vivo, reparte
    las libras, registra el pago.
  * La camaronera: responde desde un ENLACE SECRETO (/pedido/<token>) que le
    llega por WhatsApp o por correo, sin usuario ni clave. Si tiene cuenta,
    además ve sus pedidos en /marketplace/pedidos.

Todas las escrituras van en sudo DESPUÉS de comprobar quién es cada uno (la
empacadora del pedido o el dueño del enlace). El portal no tiene permisos sobre
estos modelos: no hace falta y así no se pueden tocar por RPC.
"""

import base64
import json
from datetime import timedelta

from werkzeug.exceptions import Forbidden, NotFound

from odoo import fields, http, _
from odoo.exceptions import AccessError, ValidationError
from odoo.http import request

from odoo.addons.shrimp_marketplace.controllers.utils import ShrimpPortalMixin, error_text, to_number
from odoo.addons.shrimp_user_registry.controllers.main import flash_message

from ..models.shrimp_pedido import hora_local, telefono_whatsapp

ZONA = "America/Guayaquil"
HORAS_VIGENCIA = [(1, "1 hora"), (2, "2 horas"), (4, "4 horas"), (8, "8 horas"),
                  (12, "12 horas"), (24, "1 día"), (48, "2 días")]
TIPOS_COMPROBANTE = ("application/pdf", "image/png", "image/jpeg", "image/webp")


_local = hora_local


class ShrimpPedidoBase(ShrimpPortalMixin, http.Controller):

    def _redir(self, url, error=None, mensaje=None):
        if error:
            return request.redirect("%s?error=%s" % (url, flash_message(error)))
        if mensaje:
            return request.redirect("%s?mensaje=%s" % (url, mensaje))
        return request.redirect(url)

    def _ctx_comun(self, **kw):
        kw.update({"local": _local, "error": request.params.get("error"),
                   "mensaje": request.params.get("mensaje")})
        return kw


class ShrimpPedidoEmpacadora(ShrimpPedidoBase):

    def _empacadora(self):
        socio = self._partner()
        if request.env.user._is_public() or not socio._shrimp_can("issue_price_lists"):
            raise Forbidden()
        return socio

    def _mi_pedido(self, ref):
        socio = self._empacadora()
        pedido = request.env["shrimp.pedido"].sudo().resolve_ref(ref)
        if not pedido:
            raise NotFound()
        if pedido.packer_partner_id != socio:
            raise Forbidden()
        return socio, pedido

    def _candidatas(self, socio):
        """Camaroneras a las que se puede mandar el pedido. Primero sus proveedores."""
        Partner = request.env["res.partner"].sudo()
        todas = Partner.search(Partner._shrimp_role_domain("camaronera"), order="name")
        todas = todas.filtered(lambda p: p != socio and p.shrimp_is_operational())
        tx = request.env["shrimp.transaction"].sudo().search(
            [("buyer_partner_id", "=", socio.id), ("state", "=", "done")])
        proveedores = tx.mapped("seller_partner_id") & todas
        return proveedores, todas - proveedores

    @http.route("/packer/pedidos", type="http", auth="user", website=True)
    def lista(self, **kw):
        socio = self._empacadora()
        pedidos = request.env["shrimp.pedido"].sudo().search([("packer_partner_id", "=", socio.id)])
        return request.render("shrimp_pedido.pedido_lista", self._ctx_comun(pedidos=pedidos))

    @http.route("/packer/pedidos/new", type="http", auth="user", website=True)
    def nuevo(self, **kw):
        return self._form(None, kw, [])

    @http.route("/packer/pedidos/create", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def crear(self, **post):
        socio = self._empacadora()
        form = request.httprequest.form
        refs = [r for r in form.getlist("camaroneras") if r]
        Partner = request.env["res.partner"].sudo()
        camaroneras = Partner.search([("uuid_ref", "in", refs)] + Partner._shrimp_role_domain("camaronera")) \
            if refs else Partner
        talla = request.env["shrimp.size.grade"].sudo().browse(int(post.get("size_grade_id") or 0)).exists()
        try:
            horas = int(post.get("horas") or 4)
        except ValueError:
            horas = 4
        vals = {
            "packer_partner_id": socio.id,
            "presentation": post.get("presentation") or "entero",
            "size_grade_id": talla.id,
            "grams_min": to_number(post.get("grams_min")),
            "grams_max": to_number(post.get("grams_max")),
            "qty_lb": to_number(post.get("qty_lb")),
            "min_lb": to_number(post.get("min_lb")),
            "price_per_lb": to_number(post.get("price_per_lb")),
            "payment_days": int(to_number(post.get("payment_days"), 0)),
            "advance_pct": to_number(post.get("advance_pct")),
            "payment_notes": (post.get("payment_notes") or "").strip() or False,
            "delivery_from": fields.Date.to_date(post.get("delivery_from") or None) or False,
            "delivery_to": fields.Date.to_date(post.get("delivery_to") or None) or False,
            "delivery_place": (post.get("delivery_place") or "").strip() or False,
            "transport": post.get("transport") if post.get("transport") in ("packer", "farmer") else "packer",
            "quality_notes": (post.get("quality_notes") or "").strip() or False,
            "deadline": fields.Datetime.now() + timedelta(hours=max(1, min(horas, 168))),
            "allow_counter": bool(post.get("allow_counter")),
            "auto_assign": bool(post.get("auto_assign")),
        }
        if not talla:
            return self._volver_al_form(_("Elige la talla."), post, refs)
        if not vals["delivery_from"]:
            return self._volver_al_form(_("Indica la fecha de entrega."), post, refs)
        try:
            with request.env.cr.savepoint():
                pedido = request.env["shrimp.pedido"].sudo().create(vals)
                pedido.action_publicar(socio, camaroneras)
        except (ValidationError, AccessError) as e:
            return self._volver_al_form(error_text(e), post, refs)
        return self._redir("/packer/pedidos/%s" % pedido.uuid_ref, mensaje="publicado")

    def _volver_al_form(self, error, post, refs):
        return self._form(error, post, refs)

    def _form(self, error, valores, refs):
        socio = self._empacadora()
        proveedores, otras = self._candidatas(socio)
        tallas = request.env["shrimp.size.grade"].sudo().search([("active", "=", True)])
        v = dict(valores or {})
        v["camaroneras"] = refs
        return request.render("shrimp_pedido.pedido_nuevo", {
            "proveedores": proveedores, "otras": otras, "tallas": tallas, "horas": HORAS_VIGENCIA,
            "v": v, "manana": fields.Date.context_today(request.env.user) + timedelta(days=1),
            "tel_ok": lambda p: bool(telefono_whatsapp(p)), "local": _local,
            "error": error or request.params.get("error"), "mensaje": None})

    @http.route("/packer/pedidos/<ref>", type="http", auth="user", website=True)
    def tablero(self, ref, **kw):
        socio, pedido = self._mi_pedido(ref)
        return request.render("shrimp_pedido.pedido_tablero", self._ctx_comun(
            pedido=pedido, socio=socio, hoy=fields.Date.context_today(request.env.user),
            json_firma=json.dumps(self._firma(pedido))))

    def _firma(self, pedido):
        ultimo = pedido.evento_ids[:1]
        return "%s-%s-%s" % (pedido.state, len(pedido.evento_ids), ultimo.id or 0)

    @http.route("/packer/pedidos/<ref>/estado", type="http", auth="user", website=True)
    def estado(self, ref, **kw):
        socio, pedido = self._mi_pedido(ref)
        return request.make_response(json.dumps({"firma": self._firma(pedido)}),
                                     headers=[("Content-Type", "application/json"),
                                              ("Cache-Control", "no-store")])

    def _respuesta(self, pedido, ref):
        r = request.env["shrimp.pedido.respuesta"].sudo().resolve_ref(ref)
        if not r or r.pedido_id != pedido:
            raise NotFound()
        return r

    def _accion(self, ref, fn):
        socio, pedido = self._mi_pedido(ref)
        destino = "/packer/pedidos/%s" % pedido.uuid_ref
        try:
            with request.env.cr.savepoint():
                fn(socio, pedido)
        except (ValidationError, AccessError) as e:
            return self._redir(destino, error=error_text(e))
        return self._redir(destino, mensaje="ok")

    @http.route("/packer/pedidos/<ref>/adjudicar", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def adjudicar(self, ref, **post):
        return self._accion(ref, lambda s, p: self._respuesta(p, post.get("respuesta")).action_adjudicar(
            s, to_number(post.get("lb")) or None))

    @http.route("/packer/pedidos/<ref>/rechazar", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def rechazar(self, ref, **post):
        return self._accion(ref, lambda s, p: self._respuesta(p, post.get("respuesta")).action_rechazar(
            s, (post.get("motivo") or "").strip() or None))

    @http.route("/packer/pedidos/<ref>/cerrar", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def cerrar(self, ref, **post):
        return self._accion(ref, lambda s, p: p.action_cerrar(s))

    @http.route("/packer/pedidos/<ref>/cancelar", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def cancelar(self, ref, **post):
        return self._accion(ref, lambda s, p: p.action_cancelar(s, (post.get("motivo") or "").strip() or None))

    @http.route("/packer/pedidos/<ref>/pago", type="http", auth="user", website=True,
                methods=["POST"], csrf=True)
    def pago(self, ref, **post):
        archivo = request.httprequest.files.get("comprobante")
        datos, nombre = None, None
        if archivo and archivo.filename:
            contenido = archivo.read()
            if len(contenido) > 8 * 1024 * 1024:
                socio, pedido = self._mi_pedido(ref)
                return self._redir("/packer/pedidos/%s" % pedido.uuid_ref,
                                   error=_("El comprobante pesa más de 8 MB."))
            if (archivo.mimetype or "") not in TIPOS_COMPROBANTE:
                socio, pedido = self._mi_pedido(ref)
                return self._redir("/packer/pedidos/%s" % pedido.uuid_ref,
                                   error=_("El comprobante tiene que ser PDF o imagen (PNG, JPG)."))
            datos, nombre = base64.b64encode(contenido), archivo.filename
        fecha = fields.Date.to_date(post.get("fecha") or None) or fields.Date.context_today(request.env.user)
        return self._accion(ref, lambda s, p: self._respuesta(p, post.get("respuesta")).action_registrar_pago(
            s, fecha, to_number(post.get("monto")), post.get("referencia"), datos, nombre))

    @http.route("/packer/pedidos/<ref>/whatsapp/<inv_ref>", type="http", auth="user", website=True)
    def whatsapp(self, ref, inv_ref, **kw):
        """Deja constancia del envío por WhatsApp y abre WhatsApp con el mensaje listo."""
        socio, pedido = self._mi_pedido(ref)
        inv = request.env["shrimp.pedido.invitacion"].sudo().resolve_ref(inv_ref)
        if not inv or inv.pedido_id != pedido:
            raise NotFound()
        inv.whatsapp_date = fields.Datetime.now()
        pedido._evento(_("Mensaje de WhatsApp abierto para %s.") % inv.partner_id.name, socio,
                       "whatsapp", solo_empacadora=True)
        return request.redirect(inv.url_whatsapp(), local=False)

    @http.route("/packer/pedidos/<ref>/comprobante/<resp_ref>", type="http", auth="user", website=True)
    def comprobante_empacadora(self, ref, resp_ref, **kw):
        socio, pedido = self._mi_pedido(ref)
        return _descargar(self._respuesta(pedido, resp_ref))


def _descargar(respuesta):
    adj = respuesta.payment_proof_id.sudo()
    if not adj:
        raise NotFound()
    return request.make_response(adj.raw or b"", headers=[
        ("Content-Type", adj.mimetype or "application/octet-stream"),
        ("Content-Disposition", 'inline; filename="%s"' % (adj.name or "comprobante").replace('"', ""))])


class ShrimpPedidoCamaronera(ShrimpPedidoBase):

    def _invitacion(self, token):
        inv = request.env["shrimp.pedido.invitacion"].sudo().search([("token", "=", token or "")], limit=1) \
            if token and len(token) >= 20 else None
        if not inv:
            raise NotFound()
        return inv

    @http.route("/marketplace/pedidos", type="http", auth="user", website=True)
    def mis_pedidos(self, **kw):
        socio = self._partner()
        if not socio._shrimp_can("declare_harvest"):
            raise Forbidden()
        invs = request.env["shrimp.pedido.invitacion"].sudo().search(
            [("partner_id", "=", socio.id), ("pedido_id.state", "!=", "draft")], order="id desc")
        return request.render("shrimp_pedido.pedido_recibidos", self._ctx_comun(invitaciones=invs))

    @http.route("/pedido/<token>", type="http", auth="public", website=True, sitemap=False)
    def responder_pagina(self, token, **kw):
        inv = self._invitacion(token)
        inv.marcar_visto()
        p = inv.pedido_id
        socio = inv.partner_id
        mias = p.respuesta_ids.filtered(lambda r: r.farmer_partner_id == socio and r.state != "replaced")
        historial = p.evento_ids.filtered(
            lambda e: e.farmer_partner_id == socio or (not e.private and not e.farmer_partner_id
                                                      and e.kind in ("publicado", "cerrado", "cancelado")))
        return request.render("shrimp_pedido.pedido_responder", self._ctx_comun(
            inv=inv, pedido=p, actual=inv.respuesta_actual(), mias=mias, historial=historial,
            reputacion=p.packer_partner_id.shrimp_pago_historial(),
            abierto=p.state == "open" and p.deadline > fields.Datetime.now()))

    @http.route("/pedido/<token>/responder", type="http", auth="public", website=True,
                methods=["POST"], csrf=True, sitemap=False)
    def responder(self, token, **post):
        inv = self._invitacion(token)
        destino = "/pedido/%s" % token
        try:
            with request.env.cr.savepoint():
                inv.responder(post.get("kind"), to_number(post.get("qty")), to_number(post.get("price")),
                              fields.Date.to_date(post.get("delivery_date") or None) or None, post.get("note"))
        except (ValidationError, AccessError) as e:
            return self._redir(destino, error=error_text(e))
        return self._redir(destino, mensaje="respondido")

    @http.route("/pedido/<token>/confirmar-pago", type="http", auth="public", website=True,
                methods=["POST"], csrf=True, sitemap=False)
    def confirmar_pago(self, token, **post):
        inv = self._invitacion(token)
        destino = "/pedido/%s" % token
        r = request.env["shrimp.pedido.respuesta"].sudo().resolve_ref(post.get("respuesta") or "")
        if not r or r.invitacion_id != inv:
            raise NotFound()
        try:
            with request.env.cr.savepoint():
                r.action_confirmar_pago(inv.partner_id)
        except (ValidationError, AccessError) as e:
            return self._redir(destino, error=error_text(e))
        return self._redir(destino, mensaje="pago")

    @http.route("/pedido/<token>/comprobante/<resp_ref>", type="http", auth="public", website=True, sitemap=False)
    def comprobante_camaronera(self, token, resp_ref, **kw):
        inv = self._invitacion(token)
        r = request.env["shrimp.pedido.respuesta"].sudo().resolve_ref(resp_ref)
        if not r or r.invitacion_id != inv:
            raise NotFound()
        return _descargar(r)
