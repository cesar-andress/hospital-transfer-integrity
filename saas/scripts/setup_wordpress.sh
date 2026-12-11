#!/bin/sh
set -e

echo "=== 1. Instalando y activando WooCommerce ==="
if command -v wp >/dev/null 2>&1; then
  wp plugin install woocommerce --activate --allow-root

  echo "=== 2. Creando paginas de WooCommerce, modo Live y enlaces permanentes ==="
  wp wc tool run install_pages --user=1 --allow-root
  wp option update woocommerce_store_address "Calle Hospital 1" --allow-root
  wp option update woocommerce_store_city "Madrid" --allow-root
  wp option update woocommerce_default_country "ES:M" --allow-root
  wp option update woocommerce_currency "EUR" --allow-root
  wp option update woocommerce_onboarding_profile '{"skipped":true}' --format=json --allow-root
  wp option update woocommerce_coming_soon "no" --allow-root
  wp option update woocommerce_store_pages_only "no" --allow-root
  wp rewrite structure '/%postname%/' --hard --allow-root

  echo "=== 3. Activando pago por Transferencia Bancaria (BACS) para pruebas instantaneas ==="
  wp option update woocommerce_bacs_settings '{"enabled":"yes","title":"Transferencia / Alta Inmediata","description":"Activacion inmediata de espacio seguro en Europa."}' --format=json --allow-root
fi

echo "=== 4. Creando catalogo modular (PLAN-BASE, ADDON-QUOTA, ADDON-USERS) y publicando tienda ==="
php << 'EOF'
<?php
require_once('/var/www/html/wp-load.php');

update_option('woocommerce_coming_soon', 'no');
update_option('woocommerce_store_pages_only', 'no');

$catalog = array(
    array(
        'name'  => 'Plan Inicial Clinica (100 Envios + 10 Usuarios)',
        'sku'   => 'PLAN-BASE',
        'price' => '49.00',
        'desc'  => 'Alta inicial de espacio seguro multi-tenant con 100 envios clinicos, verificacion IVS, OTP y hasta 10 cuentas de usuario.',
        'type'  => 'base',
        'quota' => 100,
        'users' => 10,
    ),
    array(
        'name'  => 'Ampliacion de Cuota (+500 Envios Clinicos)',
        'sku'   => 'ADDON-QUOTA',
        'price' => '29.00',
        'desc'  => 'Paquete adicional de 500 envios seguros para tu organizacion actual. No anade cuentas de usuario.',
        'type'  => 'addon_quota',
        'quota' => 500,
        'users' => 0,
    ),
    array(
        'name'  => 'Ampliacion de Usuarios (+15 Cuentas)',
        'sku'   => 'ADDON-USERS',
        'price' => '19.00',
        'desc'  => 'Amplia en 15 plazas el limite de profesionales activos en tu tenant. No anade cuota de mensajes.',
        'type'  => 'addon_users',
        'quota' => 0,
        'users' => 15,
    ),
);

foreach ($catalog as $item) {
    $existing_id = wc_get_product_id_by_sku($item['sku']);
    if ($existing_id) {
        echo "Producto ya existente ({$item['sku']}): ID {$existing_id}\n";
        continue;
    }

    $product = new WC_Product_Simple();
    $product->set_name($item['name']);
    $product->set_sku($item['sku']);
    $product->set_regular_price($item['price']);
    $product->set_description($item['desc']);
    $product->set_status('publish');
    $product->set_catalog_visibility('visible');
    $product->set_virtual(true);
    $pid = $product->save();

    update_post_meta($pid, '_saas_plan_type', $item['type']);
    update_post_meta($pid, '_saas_quota', $item['quota']);
    update_post_meta($pid, '_saas_users', $item['users']);
    echo "Producto creado ({$item['sku']}): ID {$pid}\n";
}

if (function_exists('wc_update_product_lookup_tables')) {
    wc_update_product_lookup_tables();
}
wp_cache_flush();
EOF

echo "=== 5. Configurando Checkout (CIF/NIF, validacion de plan base) y aprovisionamiento sincrono ==="
php << 'EOF'
<?php
require_once('/var/www/html/wp-load.php');

$func_file = get_stylesheet_directory() . '/functions.php';
$code = file_get_contents($func_file);

$marker_start = '// --- SaaS Multi-Tenant: Checkout, Validacion y Aprovisionamiento ---';
if (strpos($code, $marker_start) !== false) {
    $code = substr($code, 0, strpos($code, $marker_start));
}
$old_marker = '// --- SaaS Multi-Tenant: Campo CIF/NIF en Checkout y autocompletado ---';
if (strpos($code, $old_marker) !== false) {
    $code = substr($code, 0, strpos($code, $old_marker));
}

$snippet = <<<'PHP'
// --- SaaS Multi-Tenant: Checkout, Validacion y Aprovisionamiento ---
add_filter('http_request_host_is_external', '__return_true');

// 1. Campo obligatorio CIF/NIF en Checkout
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
        update_post_meta($order_id, '_billing_cif_nif', sanitize_text_field(wp_unslash($_POST['billing_cif_nif'])));
    }
});

// 2. Validacion preventiva en Checkout: bloquear ampliaciones si la organizacion no existe
add_action('woocommerce_checkout_process', function() {
    if (!function_exists('WC') || !WC()->cart) return;

    $has_base_plan = false;
    $has_addon = false;

    foreach (WC()->cart->get_cart() as $cart_item) {
        $pid = $cart_item['product_id'];
        $plan_type = get_post_meta($pid, '_saas_plan_type', true);
        if ($plan_type === 'base') {
            $has_base_plan = true;
        } elseif ($plan_type === 'addon_quota' || $plan_type === 'addon_users') {
            $has_addon = true;
        }
    }

    if ($has_base_plan || !$has_addon) {
        return;
    }

    $cif = isset($_POST['billing_cif_nif']) ? sanitize_text_field(wp_unslash($_POST['billing_cif_nif'])) : '';
    $email = isset($_POST['billing_email']) ? sanitize_email(wp_unslash($_POST['billing_email'])) : '';

    $check_url = add_query_arg(
        array('cif_nif' => $cif, 'email' => $email),
        'http://backend:8001/api/v1/webhooks/check-company'
    );

    $res = wp_remote_get($check_url, array('timeout' => 8));
    if (is_wp_error($res) || wp_remote_retrieve_response_code($res) !== 200) {
        wc_add_notice('No se pudo verificar si tu organizacion dispone de una suscripcion activa. Intentalo de nuevo.', 'error');
        return;
    }

    $data = json_decode(wp_remote_retrieve_body($res), true);
    if (empty($data['exists'])) {
        $shop_url = function_exists('wc_get_page_permalink') ? wc_get_page_permalink('shop') : '/shop/';
        wc_add_notice(
            '<strong>Suscripcion inicial requerida:</strong> No existe ninguna cuenta activa asociada a ese CIF/NIF o correo electronico. Los planes de ampliacion de cuota o usuarios solo estan disponibles para organizaciones existentes. Por favor, contrata primero el <strong>Plan Inicial Clinica</strong> en la <a href="' . esc_url($shop_url) . '">tienda</a>.',
            'error'
        );
    }
});

// 3. Autocompletar pedidos virtuales tras compra
add_action('woocommerce_thankyou', function($order_id) {
    if (!$order_id) return;
    $order = wc_get_order($order_id);
    if ($order && $order->has_status(array('on-hold', 'processing'))) {
        $order->update_status('completed', 'Pedido virtual completado automaticamente para aprovisionamiento SaaS.');
    }
});

// 4. Envio sincrono directo hacia FastAPI al completarse el pedido
add_action('woocommerce_order_status_completed', function($order_id) {
    if (!$order_id || get_post_meta($order_id, '_saas_provisioned', true)) return;
    $order = wc_get_order($order_id);
    if (!$order) return;

    $cif = $order->get_meta('_billing_cif_nif') ?: get_post_meta($order_id, '_billing_cif_nif', true);
    $items = array();
    $total_quota = 0;
    $total_users = 0;
    $has_base_plan = false;

    foreach ($order->get_items() as $item) {
        $product = $item->get_product();
        $pid = $product ? $product->get_id() : 0;
        $qty = $item->get_quantity();
        $plan_type = get_post_meta($pid, '_saas_plan_type', true);
        if ($plan_type === 'base') {
            $has_base_plan = true;
        }
        $q = (int) get_post_meta($pid, '_saas_quota', true) * $qty;
        $u = (int) get_post_meta($pid, '_saas_users', true) * $qty;
        $total_quota += $q;
        $total_users += $u;

        $items[] = array(
            'sku'       => $product ? $product->get_sku() : '',
            'name'      => $item->get_name(),
            'quantity'  => $qty,
            'plan_type' => $plan_type,
            'quota'     => $q,
            'users'     => $u,
        );
    }

    $payload = array(
        'id'            => $order->get_id(),
        'status'        => 'completed',
        'total'         => $order->get_total(),
        'has_base_plan' => $has_base_plan,
        'line_items'    => $items,
        'saas_delta'    => array('quota' => $total_quota, 'users' => $total_users),
        'billing'       => array(
            'first_name' => $order->get_billing_first_name(),
            'last_name'  => $order->get_billing_last_name(),
            'company'    => $order->get_billing_company(),
            'email'      => $order->get_billing_email(),
        ),
        'meta_data'     => array(
            array('key' => '_billing_cif_nif', 'value' => $cif),
        ),
    );

    $res = wp_remote_post('http://backend:8001/api/v1/webhooks/woocommerce', array(
        'timeout' => 10,
        'headers' => array('Content-Type' => 'application/json', 'X-WC-Webhook-Topic' => 'order.completed'),
        'body'    => wp_json_encode($payload),
    ));

    $code = is_wp_error($res) ? 500 : wp_remote_retrieve_response_code($res);
    $body = is_wp_error($res) ? $res->get_error_message() : wp_remote_retrieve_body($res);

    if ($code === 200) {
        update_post_meta($order_id, '_saas_provisioned', '1');
        $order->add_order_note('SaaS aprovisionado/ampliado: ' . $body);
    } else {
        $order->update_status('failed', 'Rechazado por SaaS Backend (' . $code . '): ' . $body);
    }
}, 20, 1);
PHP;

file_put_contents($func_file, rtrim($code) . "\n\n" . $snippet . "\n");
echo "functions.php sincronizado correctamente.\n";
EOF

echo "=== TODO CONFIGURADO CORRECTAMENTE ==="