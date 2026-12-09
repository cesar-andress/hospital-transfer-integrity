#!/bin/sh
set -e

echo "=== 1. Instalando y activando WooCommerce ==="
wp plugin install woocommerce --activate --allow-root

echo "=== 2. Creando paginas de WooCommerce (Tienda, Carrito, Checkout) y enlaces permanentes ==="
wp wc tool run install_pages --user=1 --allow-root
wp option update woocommerce_store_address "Calle Hospital 1" --allow-root
wp option update woocommerce_store_city "Madrid" --allow-root
wp option update woocommerce_default_country "ES:M" --allow-root
wp option update woocommerce_currency "EUR" --allow-root
wp option update woocommerce_onboarding_profile '{"skipped":true}' --format=json --allow-root
wp rewrite structure '/%postname%/' --hard --allow-root

echo "=== 3. Activando pago por Transferencia Bancaria (BACS) para pruebas instantaneas ==="
wp option update woocommerce_bacs_settings '{"enabled":"yes","title":"Transferencia / Alta Inmediata","description":"Activacion inmediata de espacio seguro en Europa."}' --format=json --allow-root

echo "=== 4. Creando producto de suscripcion si no existe ==="
EXISTING_PROD=$(wp post list --post_type=product --field=ID --allow-root | head -n 1)
if [ -z "$EXISTING_PROD" ]; then
  wp wc product create \
    --name="Plan Clinica Europea (100 Envios + 10 Cuentas)" \
    --type=simple \
    --regular_price="49.00" \
    --virtual=true \
    --description="Espacio aislado en Europa con verificacion de integridad IVS y doble factor OTP." \
    --user=1 \
    --allow-root
fi

echo "=== 5. Registrando Webhook hacia FastAPI (Pedido completado) ==="
wp eval '
global $wpdb;
$exists = $wpdb->get_var("SELECT webhook_id FROM {$wpdb->prefix}wc_webhooks WHERE delivery_url LIKE \"%api/v1/webhooks/woocommerce%\" LIMIT 1");
if (!$exists) {
    $webhook = new WC_Webhook();
    $webhook->set_name("Provisioning FastAPI SaaS");
    $webhook->set_user_id(1);
    $webhook->set_topic("order.completed");
    $webhook->set_secret("saas-demo-secret");
    $webhook->set_delivery_url("http://backend:8001/api/v1/webhooks/woocommerce");
    $webhook->set_status("active");
    $webhook->set_api_version("wp_api_v3");
    $id = $webhook->save();
    echo "Webhook creado con ID: " . $id . PHP_EOL;
} else {
    echo "Webhook ya existente con ID: " . $exists . PHP_EOL;
}
' --allow-root

echo "=== 6. Anadiendo campo CIF/NIF en Checkout + autocompletado de pedidos virtuales ==="
THEME_DIR=$(wp eval 'echo get_stylesheet_directory();' --allow-root)
FUNC_FILE="$THEME_DIR/functions.php"

if ! grep -q "billing_cif_nif" "$FUNC_FILE"; then
cat << 'EOF' >> "$FUNC_FILE"

// --- SaaS Multi-Tenant: Campo CIF/NIF en Checkout y autocompletado ---
add_filter('woocommerce_checkout_fields', function($fields) {
    $fields['billing']['billing_company']['required'] = true;
    $fields['billing']['billing_cif_nif'] = array(
        'type'        => 'text',
        'label'       => 'CIF / NIF de la Organizacion',
        'placeholder' => 'Ej. B12345678',
        'required'    => true,
        'class'       => array('form-row-wide'),
        'priority'    => 35,
    );
    return $fields;
});

add_action('woocommerce_checkout_update_order_meta', function($order_id) {
    if (!empty($_POST['billing_cif_nif'])) {
        update_post_meta($order_id, '_billing_cif_nif', sanitize_text_field($_POST['billing_cif_nif']));
    }
});

// Autocompletar pedidos virtuales pagados para disparar el webhook al instante
add_action('woocommerce_thankyou', function($order_id) {
    if (!$order_id) return;
    $order = wc_get_order($order_id);
    if ($order && $order->has_status(array('on-hold', 'processing'))) {
        $order->update_status('completed', 'Pedido virtual completado automaticamente para aprovisionamiento SaaS.');
    }
});
EOF
fi

echo "=== TODO CONFIGURADO CORRECTAMENTE ==="
