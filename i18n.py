"""Customer-side texts in 4 languages (en, ru, vi, zh). Admin panel stays English."""
from . import database as d

LANGS = {"en": "🇬🇧 English", "ru": "🇷🇺 Русский", "vi": "🇻🇳 Tiếng Việt", "zh": "🇨🇳 中文"}

T = {
 "welcome": {
  "en": "Welcome to {brand}, {name}!\n\nSelect an action below:",
  "ru": "Добро пожаловать в {brand}, {name}!\n\nВыберите действие ниже:",
  "vi": "Chào mừng bạn đến với {brand}, {name}!\n\nHãy chọn một thao tác bên dưới:",
  "zh": "欢迎来到 {brand}，{name}！\n\n请选择下方操作："},
 "b_catalog": {"en": "Catalog", "ru": "Каталог", "vi": "Danh mục", "zh": "商品目录"},
 "b_profile": {"en": "Profile", "ru": "Профиль", "vi": "Hồ sơ", "zh": "个人资料"},
 "b_misc": {"en": "Misc", "ru": "Разное", "vi": "Khác", "zh": "更多"},
 "b_back": {"en": "Back", "ru": "Назад", "vi": "Quay lại", "zh": "返回"},
 "b_tocat": {"en": "To Catalog", "ru": "В каталог", "vi": "Về danh mục", "zh": "返回目录"},
 "cat_title": {
  "en": "<b>Product Catalog</b>\nChoose a category:",
  "ru": "<b>Каталог товаров</b>\nВыберите категорию:",
  "vi": "<b>Danh mục sản phẩm</b>\nChọn một danh mục:",
  "zh": "<b>商品目录</b>\n请选择分类："},
 "choose_prod": {"en": "Choose a product:", "ru": "Выберите товар:", "vi": "Chọn sản phẩm:", "zh": "请选择商品："},
 "oos": {"en": " (Out of stock)", "ru": " (Нет в наличии)", "vi": " (Hết hàng)", "zh": "（缺货）"},
 "profile_t": {"en": "Your Profile", "ru": "Ваш профиль", "vi": "Hồ sơ của bạn", "zh": "您的个人资料"},
 "p_username": {"en": "Username", "ru": "Имя пользователя", "vi": "Tên người dùng", "zh": "用户名"},
 "p_balance": {"en": "Balance", "ru": "Баланс", "vi": "Số dư", "zh": "余额"},
 "p_stats": {"en": "All-time stats", "ru": "Статистика за всё время", "vi": "Thống kê toàn thời gian", "zh": "累计统计"},
 "p_topups": {"en": "Top-ups", "ru": "Пополнения", "vi": "Nạp tiền", "zh": "充值"},
 "p_orders": {"en": "Fulfilled orders", "ru": "Выполненные заказы", "vi": "Đơn hàng hoàn tất", "zh": "已完成订单"},
 "p_items": {"en": "Items purchased", "ru": "Куплено товаров", "vi": "Sản phẩm đã mua", "zh": "已购商品数"},
 "p_spent": {"en": "Purchase total", "ru": "Сумма покупок", "vi": "Tổng chi tiêu", "zh": "购买总额"},
 "p_refunds": {"en": "Refunds to balance", "ru": "Возвраты на баланс", "vi": "Hoàn tiền vào số dư", "zh": "退款至余额"},
 "b_topup": {"en": "Top up balance", "ru": "Пополнить баланс", "vi": "Nạp tiền", "zh": "充值余额"},
 "b_mypur": {"en": "My purchases", "ru": "Мои покупки", "vi": "Đơn đã mua", "zh": "我的购买"},
 "b_repl": {"en": "Replacement", "ru": "Замена", "vi": "Đổi sản phẩm", "zh": "换货"},
 "choose_method": {"en": "Choose payment method:", "ru": "Выберите способ оплаты:",
                   "vi": "Chọn phương thức thanh toán:", "zh": "请选择支付方式："},
 "not_found": {"en": "Not found", "ru": "Не найдено", "vi": "Không tìm thấy", "zh": "未找到"},
 "in_stock": {"en": "In stock", "ru": "В наличии", "vi": "Còn hàng", "zh": "库存"},
 "price": {"en": "Price", "ru": "Цена", "vi": "Giá", "zh": "价格"},
 "b_buy": {"en": "Buy now", "ru": "Купить", "vi": "Mua ngay", "zh": "立即购买"},
 "oos_alert": {"en": "Out of stock", "ru": "Нет в наличии", "vi": "Hết hàng", "zh": "缺货"},
 "no_bal": {"en": "Not enough balance. Top up from Profile.",
            "ru": "Недостаточно средств. Пополните баланс в профиле.",
            "vi": "Số dư không đủ. Hãy nạp tiền trong Hồ sơ.",
            "zh": "余额不足，请在个人资料中充值。"},
 "buy_ok": {"en": "Purchase successful", "ru": "Покупка успешна", "vi": "Mua hàng thành công", "zh": "购买成功"},
 "no_pur": {"en": "No purchases", "ru": "Покупок нет", "vi": "Chưa có đơn nào", "zh": "暂无购买记录"},
 "b_support": {"en": "Support", "ru": "Поддержка", "vi": "Hỗ trợ", "zh": "客服"},
 "b_lang": {"en": "Language", "ru": "Язык", "vi": "Ngôn ngữ", "zh": "语言"},
 "choose_lang": {"en": "Choose your language:", "ru": "Выберите язык:", "vi": "Chọn ngôn ngữ của bạn:", "zh": "请选择语言："},
 "lang_saved": {"en": "Language saved", "ru": "Язык сохранён", "vi": "Đã lưu ngôn ngữ", "zh": "语言已保存"},
 "misc_default": {"en": "Contact the admin for support.", "ru": "Свяжитесь с администратором для поддержки.",
                  "vi": "Liên hệ quản trị viên để được hỗ trợ.", "zh": "如需帮助，请联系管理员。"},
 "amt_auto": {
  "en": "Send the amount in <b>USDT</b> to top up (min {min}) or /cancel:",
  "ru": "Отправьте сумму пополнения в <b>USDT</b> (мин. {min}) или /cancel:",
  "vi": "Gửi số tiền nạp bằng <b>USDT</b> (tối thiểu {min}) hoặc /cancel:",
  "zh": "请发送充值金额（<b>USDT</b>，最低 {min}），或 /cancel："},
 "no_details": {"en": "Payment details not set by admin yet.", "ru": "Реквизиты ещё не заданы администратором.",
                "vi": "Quản trị viên chưa cài đặt thông tin thanh toán.", "zh": "管理员尚未设置收款信息。"},
 "amt_manual": {
  "en": "Send the amount in <b>USDT</b> you will pay (or /cancel):",
  "ru": "Отправьте сумму в <b>USDT</b>, которую вы оплатите (или /cancel):",
  "vi": "Gửi số tiền <b>USDT</b> bạn sẽ thanh toán (hoặc /cancel):",
  "zh": "请发送您将支付的金额（<b>USDT</b>），或 /cancel："},
 "bad_num": {"en": "Send a valid number, e.g. 5 or 10.5", "ru": "Отправьте корректное число, например 5 или 10.5",
             "vi": "Hãy gửi một số hợp lệ, ví dụ 5 hoặc 10.5", "zh": "请发送有效数字，例如 5 或 10.5"},
 "min_is": {"en": "Minimum is {min} USDT", "ru": "Минимум {min} USDT", "vi": "Tối thiểu {min} USDT", "zh": "最低金额为 {min} USDT"},
 "send_proof": {
  "en": "Now send payment proof: TXID / order ID / screenshot.",
  "ru": "Теперь отправьте подтверждение оплаты: TXID / номер заказа / скриншот.",
  "vi": "Bây giờ hãy gửi bằng chứng thanh toán: TXID / mã đơn / ảnh chụp màn hình.",
  "zh": "请发送付款凭证：TXID / 订单号 / 截图。"},
 "req_sent": {"en": "Request sent. Admin will verify and credit your balance.",
              "ru": "Заявка отправлена. Администратор проверит платёж и пополнит ваш баланс.",
              "vi": "Đã gửi yêu cầu. Quản trị viên sẽ xác minh và cộng tiền vào số dư của bạn.",
              "zh": "申请已提交，管理员核实后将为您充值。"},
 "cancelled": {"en": "Cancelled.", "ru": "Отменено.", "vi": "Đã hủy.", "zh": "已取消。"},
 "inv_cancelled": {"en": "Invoice cancelled.", "ru": "Счёт отменён.", "vi": "Đã hủy hóa đơn.", "zh": "账单已取消。"},
 "b_cancel_inv": {"en": "Cancel invoice", "ru": "Отменить счёт", "vi": "Hủy hóa đơn", "zh": "取消账单"},
 "busy": {"en": "Server busy, try again in a minute.", "ru": "Сервер занят, попробуйте через минуту.",
          "vi": "Máy chủ đang bận, hãy thử lại sau một phút.", "zh": "服务器繁忙，请一分钟后重试。"},
 "inv_text": {
  "en": "<b>Invoice #{id}</b>\n\n{where}\n\nSend EXACTLY: <code>{amt}</code> USDT\n\nExact amount is required (it identifies your payment). Valid for {min} min. Balance is credited automatically after payment.",
  "ru": "<b>Счёт #{id}</b>\n\n{where}\n\nОтправьте РОВНО: <code>{amt}</code> USDT\n\nТочная сумма обязательна (по ней определяется ваш платёж). Действует {min} мин. Баланс пополнится автоматически после оплаты.",
  "vi": "<b>Hóa đơn #{id}</b>\n\n{where}\n\nHãy gửi CHÍNH XÁC: <code>{amt}</code> USDT\n\nBắt buộc đúng số tiền (dùng để nhận diện thanh toán của bạn). Có hiệu lực {min} phút. Số dư được cộng tự động sau khi thanh toán.",
  "zh": "<b>账单 #{id}</b>\n\n{where}\n\n请精确转账：<code>{amt}</code> USDT\n\n必须金额完全一致（用于识别您的付款）。有效期 {min} 分钟。付款后余额将自动到账。"},
 "paid": {"en": "Payment received: <b>{amt} USDT</b> added to your balance.",
          "ru": "Платёж получен: <b>{amt} USDT</b> зачислено на ваш баланс.",
          "vi": "Đã nhận thanh toán: <b>{amt} USDT</b> đã được cộng vào số dư của bạn.",
          "zh": "已收到付款：<b>{amt} USDT</b> 已充值到您的余额。"},
 "bal_upd": {"en": "Balance updated: {amt} USDT", "ru": "Баланс обновлён: {amt} USDT",
             "vi": "Số dư đã được cập nhật: {amt} USDT", "zh": "余额已更新：{amt} USDT"},
 "tp_ok": {"en": "Top-up {amt} USDT approved.", "ru": "Пополнение {amt} USDT подтверждено.",
           "vi": "Yêu cầu nạp {amt} USDT đã được duyệt.", "zh": "充值 {amt} USDT 已通过。"},
 "tp_no": {"en": "Top-up {amt} USDT rejected.", "ru": "Пополнение {amt} USDT отклонено.",
           "vi": "Yêu cầu nạp {amt} USDT đã bị từ chối.", "zh": "充值 {amt} USDT 已被拒绝。"},
 "need_more": {
  "en": "Not enough balance.\nOrder: <b>{qty} × {name}</b>\nTotal: <b>{price}</b> USDT · Your balance: <b>{bal}</b> USDT\nTo pay: <b>{need}</b> USDT\n\nChoose a chain to pay directly:",
  "ru": "Недостаточно средств.\nЗаказ: <b>{qty} × {name}</b>\nИтого: <b>{price}</b> USDT · Ваш баланс: <b>{bal}</b> USDT\nК оплате: <b>{need}</b> USDT\n\nВыберите сеть для прямой оплаты:",
  "vi": "Số dư không đủ.\nĐơn hàng: <b>{qty} × {name}</b>\nTổng: <b>{price}</b> USDT · Số dư của bạn: <b>{bal}</b> USDT\nCần thanh toán: <b>{need}</b> USDT\n\nChọn mạng để thanh toán trực tiếp:",
  "zh": "余额不足。\n订单：<b>{qty} × {name}</b>\n合计：<b>{price}</b> USDT · 您的余额：<b>{bal}</b> USDT\n需支付：<b>{need}</b> USDT\n\n请选择链进行直接支付："},
 "inv_product": {
  "en": "\n\n<b>{qty} × {name}</b> will be delivered automatically after payment.",
  "ru": "\n\n<b>{qty} × {name}</b> будет выдан автоматически после оплаты.",
  "vi": "\n\n<b>{qty} × {name}</b> sẽ được giao tự động sau khi thanh toán.",
  "zh": "\n\n付款后将自动发货：<b>{qty} × {name}</b>。"},
 "manual_direct": {
  "en": "Pay exactly <b>{need}</b> USDT, then send payment proof: TXID / order ID / screenshot.",
  "ru": "Оплатите ровно <b>{need}</b> USDT, затем отправьте подтверждение: TXID / номер заказа / скриншот.",
  "vi": "Hãy thanh toán chính xác <b>{need}</b> USDT, sau đó gửi bằng chứng: TXID / mã đơn / ảnh chụp màn hình.",
  "zh": "请精确支付 <b>{need}</b> USDT，然后发送付款凭证：TXID / 订单号 / 截图。"},
 "qty_title": {
  "en": "<b>{name}</b>\nPrice: {price} USDT each · In stock: {n}\n\nChoose quantity:",
  "ru": "<b>{name}</b>\nЦена: {price} USDT за шт. · В наличии: {n}\n\nВыберите количество:",
  "vi": "<b>{name}</b>\nGiá: {price} USDT/cái · Còn hàng: {n}\n\nChọn số lượng:",
  "zh": "<b>{name}</b>\n单价：{price} USDT · 库存：{n}\n\n请选择数量："},
 "b_custom": {"en": "Other amount", "ru": "Другое количество", "vi": "Số lượng khác", "zh": "其他数量"},
 "ask_qty": {"en": "Send the quantity (1–{max}) or /cancel:", "ru": "Отправьте количество (1–{max}) или /cancel:",
             "vi": "Gửi số lượng (1–{max}) hoặc /cancel:", "zh": "请发送数量（1–{max}），或 /cancel："},
 "bad_qty": {"en": "Send a whole number from 1 to {max}.", "ru": "Отправьте целое число от 1 до {max}.",
             "vi": "Hãy gửi một số nguyên từ 1 đến {max}.", "zh": "请发送 1 到 {max} 之间的整数。"},
 "only_n": {"en": "Only {n} in stock.", "ru": "В наличии только {n}.", "vi": "Chỉ còn {n} sản phẩm.", "zh": "库存仅剩 {n} 件。"},
 "pay_no_stock": {
  "en": "The product just went out of stock. Your payment is safe on your balance.",
  "ru": "Товар только что закончился. Ваш платёж сохранён на балансе.",
  "vi": "Sản phẩm vừa hết hàng. Khoản thanh toán của bạn đã nằm trong số dư.",
  "zh": "该商品刚刚售罄，您的付款已保存在余额中。"},
 "addr_bep20": {"en": "USDT (BEP20 / BSC) address:", "ru": "Адрес USDT (BEP20 / BSC):",
                "vi": "Địa chỉ USDT (BEP20 / BSC):", "zh": "USDT (BEP20 / BSC) 地址："},
 "addr_tron": {"en": "USDT (TRC20 / TRON) address:", "ru": "Адрес USDT (TRC20 / TRON):",
               "vi": "Địa chỉ USDT (TRC20 / TRON):", "zh": "USDT (TRC20 / TRON) 地址："},
}


def tr(lg, key, **kw):
    row = T[key]
    s = row.get(lg) or row["en"]
    return s.format(**kw) if kw else s


def from_code(code):
    c = (code or "").lower()
    for k in ("ru", "vi", "zh"):
        if c.startswith(k):
            return k
    return "en"


async def lang(uid):
    r = await d.one("SELECT lang FROM users WHERE id=?", uid)
    return r[0] if r and r[0] in LANGS else "en"
