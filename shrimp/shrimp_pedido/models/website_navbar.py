from odoo import api, models


class Website(models.Model):
    _inherit = "website"

    @api.model
    def _shrimp_nav_entries(self, partner):
        entradas = super()._shrimp_nav_entries(partner)
        entradas += [
            {"section": "buy", "key": "shrimp_orders", "sequence": 3,
             "label": "Pedidos de camarón",
             "url": "/packer/pedidos", "icon": "fa-bullhorn", "tone": "teal",
             "caps": ("issue_price_lists",),
             "desc": "Pide la talla y el precio que necesitas a las camaroneras que elijas."},
            {"section": "sell", "key": "shrimp_orders_received", "sequence": 45,
             "label": "Pedidos recibidos",
             "url": "/marketplace/pedidos", "icon": "fa-bullhorn", "tone": "teal",
             "caps": ("declare_harvest",),
             "desc": "Lo que te piden las empacadoras. Responde en un toque."},
        ]
        return entradas
