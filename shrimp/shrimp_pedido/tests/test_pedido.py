"""Pedido de camarón: de la publicación al pago confirmado."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, tagged

from odoo.addons.shrimp_marketplace.tests.common import CLAVE, crear_socios
from odoo.addons.shrimp_pedido.models.shrimp_pedido import telefono_whatsapp


@tagged("post_install", "-at_install")
class TestPedido(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.s = crear_socios(cls.env, "ped")
        Socio = cls.env["res.partner"]
        cls.emp = Socio.create({
            "name": "Empacadora ped", "is_company": True, "email": "emp.ped@prueba.test",
            "vat_or_id": "0944400031001", "shrimp_user_type": "empacadora",
            "emp_razon_social": "Empacadora ped S.A.", "emp_capacidad_lb_dia": 50000,
            "shrimp_account_state": "approved"})
        cls.env["res.users"].create({
            "name": cls.emp.name, "login": "emp.ped", "partner_id": cls.emp.id, "password": CLAVE,
            "group_ids": [(6, 0, [cls.env.ref("base.group_portal").id])]})
        cls.cam1 = cls.s["cam"]
        cls.cam1.write({"shrimp_account_state": "approved", "phone": "0991234567"})
        cls.cam2 = Socio.create({
            "name": "Camaronera dos ped", "is_company": True, "email": "cam2.ped@prueba.test",
            "vat_or_id": "0911100005001", "shrimp_user_type": "camaronera",
            "farm_razon_social": "Cam2 S.A.", "farm_representante": "Rep", "farm_telefono": "04-1234567",
            "farm_ubicacion": "El Oro", "shrimp_account_state": "approved"})
        cls.talla = cls.env["shrimp.size.grade"].search([("presentation", "=", "entero")], limit=1)

    def _pedido(self, **extra):
        vals = {
            "packer_partner_id": self.emp.id, "presentation": "entero", "size_grade_id": self.talla.id,
            "grams_min": 20, "grams_max": 24, "qty_lb": 20000, "price_per_lb": 3.20,
            "payment_days": 8, "advance_pct": 30,
            "delivery_from": fields.Date.today() + timedelta(days=2),
            "deadline": fields.Datetime.now() + timedelta(hours=4),
        }
        vals.update(extra)
        p = self.env["shrimp.pedido"].sudo().create(vals)
        p.action_publicar(self.emp, self.cam1 | self.cam2)
        return p

    def _inv(self, p, socio):
        return p.invitacion_ids.filtered(lambda i: i.partner_id == socio)

    # ------------------------------------------------------------------
    def test_publicar_crea_invitaciones_y_enlaces(self):
        p = self._pedido()
        self.assertEqual(p.state, "open")
        self.assertTrue(p.name.startswith("PED-"))
        self.assertEqual(len(p.invitacion_ids), 2)
        self.assertEqual(len(set(p.invitacion_ids.mapped("token"))), 2)
        inv1 = self._inv(p, self.cam1)
        self.assertIn("wa.me/593991234567", inv1.url_whatsapp())
        self.assertIn("/pedido/" + inv1.token, inv1.mensaje_whatsapp())
        # Sin celular válido (un fijo), el enlace deja elegir el contacto.
        self.assertTrue(self._inv(p, self.cam2).url_whatsapp().startswith("https://wa.me/?text="))
        self.assertTrue(p.evento_ids.filtered(lambda e: e.kind == "publicado"))

    def test_solo_la_empacadora_publica_y_decide(self):
        p = self.env["shrimp.pedido"].sudo().create({
            "packer_partner_id": self.emp.id, "presentation": "entero", "size_grade_id": self.talla.id,
            "qty_lb": 1000, "price_per_lb": 3, "delivery_from": fields.Date.today(),
            "deadline": fields.Datetime.now() + timedelta(hours=1)})
        with self.assertRaises(AccessError):
            p.action_publicar(self.cam1, self.cam2)
        p.action_publicar(self.emp, self.cam1)
        r = self._inv(p, self.cam1).responder("accept", 1000)
        with self.assertRaises(AccessError):
            r.action_adjudicar(self.cam1, 1000)

    def test_repartir_entre_dos_camaroneras_con_contraoferta(self):
        p = self._pedido()
        r1 = self._inv(p, self.cam1).responder("accept", 12000)
        r2 = self._inv(p, self.cam2).responder("counter", 10000, 3.35, note="Cosecho el jueves")
        self.assertEqual(r1.price_per_lb, 3.20)
        tx1 = r1.action_adjudicar(self.emp, 12000)
        self.assertEqual(tx1.state, "pending_verification")
        ver = self.env["shrimp.verification"].sudo().search([("transaction_id", "=", tx1.id)])
        self.assertEqual(ver.verification_mode, "declared")
        self.assertFalse(ver.verifier_partner_id)
        self.assertEqual(tx1.seller_partner_id, self.cam1)
        self.assertEqual(tx1.buyer_partner_id, self.emp)
        self.assertAlmostEqual(p.remaining_lb, 8000)
        # A la contraoferta solo le caben las 8000 que faltan.
        with self.assertRaises(ValidationError):
            r2.action_adjudicar(self.emp, 10000)
        tx2 = r2.action_adjudicar(self.emp, 8000)
        self.assertAlmostEqual(tx2.price_unit, 3.35)
        self.assertEqual(p.state, "closed", "Cubiertas las libras, el pedido se cierra solo.")
        self.assertAlmostEqual(r1.awarded_amount, 12000 * 3.20)
        self.assertAlmostEqual(r1.advance_amount, 12000 * 3.20 * 0.30)
        self.assertEqual(r1.payment_due_date, p.delivery_from + timedelta(days=8))
        # El lote nació de la camaronera, reservado entero por la compra.
        self.assertEqual(r1.product_id.seller_partner_id, self.cam1)
        self.assertAlmostEqual(r1.product_id.available_qty, 0.0)

    def test_un_solo_camaronero_cubre_todo(self):
        p = self._pedido()
        r = self._inv(p, self.cam2).responder("accept", 20000)
        r.action_adjudicar(self.emp)
        self.assertEqual(p.state, "closed")
        self.assertAlmostEqual(p.awarded_lb, 20000)

    def test_asignacion_automatica_por_orden_de_llegada(self):
        p = self._pedido(qty_lb=10000, auto_assign=True)
        r1 = self._inv(p, self.cam1).responder("accept", 6000)
        self.assertEqual(r1.state, "awarded")
        r2 = self._inv(p, self.cam2).responder("accept", 6000)
        self.assertEqual(r2.state, "awarded")
        self.assertAlmostEqual(r2.awarded_lb, 4000, msg="Al segundo solo le toca lo que faltaba.")
        self.assertEqual(p.state, "closed")

    def test_la_contraoferta_nunca_se_adjudica_sola(self):
        p = self._pedido(auto_assign=True)
        r = self._inv(p, self.cam1).responder("counter", 5000, 3.50)
        self.assertEqual(r.state, "pending")

    def test_reglas_de_respuesta(self):
        p = self._pedido(allow_counter=False, min_lb=3000)
        inv = self._inv(p, self.cam1)
        with self.assertRaises(ValidationError):
            inv.responder("counter", 5000, 3.5)
        with self.assertRaises(ValidationError):
            inv.responder("accept", 1000)
        with self.assertRaises(ValidationError):
            inv.responder("accept", 25000)
        # Cambiar de idea reemplaza la respuesta anterior.
        r1 = inv.responder("accept", 5000)
        r2 = inv.responder("none")
        self.assertEqual(r1.state, "replaced")
        self.assertEqual(inv.respuesta_actual(), r2)
        p.deadline = fields.Datetime.now() - timedelta(minutes=1)
        with self.assertRaises(ValidationError):
            inv.responder("accept", 5000)

    def test_vence_por_tiempo(self):
        p = self._pedido()
        self._inv(p, self.cam1).responder("accept", 5000)
        p.deadline = fields.Datetime.now() - timedelta(minutes=1)
        self.env["shrimp.pedido"]._cron_vencer()
        self.assertEqual(p.state, "expired")
        self.assertEqual(p.respuesta_ids.filtered(lambda r: r.state != "replaced").state, "declined")

    def test_pago_registrado_y_confirmado(self):
        p = self._pedido()
        r = self._inv(p, self.cam1).responder("accept", 20000)
        r.action_adjudicar(self.emp)
        with self.assertRaises(ValidationError):
            r.action_confirmar_pago(self.cam1)  # todavía no hay pago registrado
        r.action_registrar_pago(self.emp, fields.Date.today(), r.awarded_amount, "TRF-123",
                                b"JVBERi0xLjQK", "comprobante.pdf")
        self.assertEqual(r.payment_state, "declared")
        self.assertTrue(r.payment_proof_id)
        with self.assertRaises(AccessError):
            r.action_confirmar_pago(self.cam2)
        r.action_confirmar_pago(self.cam1)
        self.assertEqual(r.payment_state, "confirmed")
        self.assertEqual(self.emp.shrimp_pago_historial(), {"pagados": 1, "a_tiempo": 1})

    def test_recordatorio_y_atraso_de_pago(self):
        p = self._pedido()
        r = self._inv(p, self.cam1).responder("accept", 20000)
        r.action_adjudicar(self.emp)
        r.payment_due_date = fields.Date.today() - timedelta(days=1)
        self.assertTrue(r.es_vencido())
        self.env["shrimp.pedido.respuesta"]._cron_pagos()
        self.assertTrue(r.overdue_sent)
        self.assertTrue(p.evento_ids.filtered(lambda e: e.kind == "atraso"))

    def test_cancelar_solo_sin_adjudicaciones(self):
        p = self._pedido()
        r = self._inv(p, self.cam1).responder("accept", 5000)
        r.action_adjudicar(self.emp, 5000)
        with self.assertRaises(ValidationError):
            p.action_cancelar(self.emp)
        p.action_cerrar(self.emp)
        self.assertEqual(p.state, "closed")

    def test_como_usuarios_reales(self):
        """Lo que pasa en la vida real: adjudica la empacadora con su usuario de
        portal, y una camaronera acepta desde su enlace como usuario público
        (con asignación automática). Las pruebas como administrador no veían
        que la alta del lote exige que el usuario sea el dueño."""
        u_emp = self.env["res.users"].search([("login", "=", "emp.ped")])
        publico = self.env.ref("base.public_user")
        p = self._pedido(qty_lb=10000)
        r = self._inv(p, self.cam1).with_user(publico).sudo().responder("accept", 6000)
        tx = r.with_user(u_emp).sudo().action_adjudicar(self.emp, 6000)
        self.assertEqual(tx.seller_partner_id, self.cam1)
        p.auto_assign = True
        r2 = self._inv(p, self.cam2).with_user(publico).sudo().responder("accept", 4000)
        self.assertEqual(r2.state, "awarded")
        self.assertEqual(p.state, "closed")

    def test_numeros_de_whatsapp(self):
        self.assertEqual(telefono_whatsapp(self.cam1), "593991234567")
        self.assertEqual(telefono_whatsapp(self.cam2), "")  # fijo 04-...
        self.cam2.phone = "+593 98 765 4321"
        self.assertEqual(telefono_whatsapp(self.cam2), "593987654321")

    # ------------------------------------------------------------------ páginas
    def test_paginas(self):
        p = self._pedido()
        inv = self._inv(p, self.cam1)
        r = self.url_open("/pedido/%s" % inv.token)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Acepto", r.text)
        self.assertIn(self.emp.name, r.text)
        self.assertTrue(inv.seen_date)
        self.assertEqual(self.url_open("/pedido/token-que-no-existe-0000000000").status_code, 404)
        self.authenticate("emp.ped", CLAVE)
        self.assertEqual(self.url_open("/packer/pedidos").status_code, 200)
        nuevo = self.url_open("/packer/pedidos/new")
        self.assertEqual(nuevo.status_code, 200)
        self.assertIn(self.cam2.name, nuevo.text)
        tablero = self.url_open("/packer/pedidos/%s" % p.uuid_ref)
        self.assertEqual(tablero.status_code, 200)
        self.assertIn(self.cam1.name, tablero.text)
        self.assertEqual(self.url_open("/packer/pedidos/%s/estado" % p.uuid_ref).status_code, 200)
        # La camaronera no entra al tablero de la empacadora.
        self.authenticate("cam.secped", CLAVE)
        self.assertEqual(self.url_open("/packer/pedidos/%s" % p.uuid_ref).status_code, 403)
        self.assertEqual(self.url_open("/marketplace/pedidos").status_code, 200)
