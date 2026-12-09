{
    "name": "CamaronMarket · Pedidos de camarón",
    "version": "19.0.1.0.2",
    "summary": "La empacadora pide camarón a las camaroneras que elige; ellas responden en un toque.",
    "description": """
Pedido de camarón (pedido por Ecuamarisco, dic-2026)
====================================================

La empacadora publica qué necesita (talla, gramaje, libras, precio, forma de
pago y fecha) y se lo manda solo a las camaroneras que elige, por correo y por
WhatsApp. Cada camaronera responde desde un enlace, sin usuario ni clave:
acepta, contraoferta o «no tengo». La empacadora reparte el pedido entre una o
varias, y cada adjudicación se vuelve una compra de la plataforma con la
liquidación de planta declarada por las partes (sin verificadora externa).
El pago se registra (comprobante) y la camaronera confirma que lo recibió.
""",
    "author": "Carlos Carballo",
    "license": "LGPL-3",
    "category": "Industries",
    "depends": ["shrimp_packer", "shrimp_verification", "shrimp_marketplace", "shrimp_user_registry", "website"],
    "data": [
        "security/ir.model.access.csv",
        "data/sequence.xml",
        "data/mail_template.xml",
        "data/cron.xml",
        "views/pedido_templates.xml",
        "views/pedido_backend.xml",
    ],
    "installable": True,
    "application": False,
}
