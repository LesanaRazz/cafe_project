import sqlite3
import requests
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash
from init_db import ensure_bonus_column
import matplotlib
import os
from dotenv import load_dotenv

load_dotenv()  # Загружает переменные из файла .env

matplotlib.use('Agg')
import matplotlib.pyplot as plt
import pandas as pd

app = Flask(__name__)
app.secret_key = os.getenv('FLASK_SECRET_KEY', 'default_dev_key')
DB_PATH = 'restaurant_analytics.db'
DELIVERY_FEE = 200          # стоимость доставки курьером, ₽
FREE_DELIVERY_FROM = 1500   # от этой суммы заказа доставка бесплатна, ₽
BONUS_CASHBACK = 0.05         # доля заказа, которая возвращается бонусами
BONUS_MAX_SHARE = 0.30       # бонусами можно оплатить не больше этой доли стоимости блюд
BASKET_OFFER_PREFIX = "Корзина 'Базовая'"   # название корзины, которую предлагаем (начало названия в меню)
BASKET_OFFER_COMPONENTS = ("Ржаной хлеб с тмином", "Травяной чай (Зверобой, мята, чабрец)")  # блюда из её состава


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def ensure_schema():
    # Добавляет в старую базу колонки, появившиеся позже (site_orders.bonus_spent)
    conn = sqlite3.connect(DB_PATH)
    ensure_bonus_column(conn)
    conn.close()


ensure_schema()


def max_bonus_to_spend(balance, dishes_total):
    # Сколько бонусов можно списать: не больше баланса и не больше BONUS_MAX_SHARE от стоимости блюд
    return max(0, min(balance, int(dishes_total * BONUS_MAX_SHARE)))


def clean_cart():
    # Возвращает корзину только с доступными блюдами. Блюда, которые админ скрыл
    # (is_active = 0) или удалил, убираются и из сессии, чтобы счётчик не врал
    session_cart = session.get('cart', {})
    if not session_cart:
        return {}
    ids = [int(k) for k in session_cart]
    marks = ','.join('?' * len(ids))
    conn = get_db_connection()
    rows = conn.execute(f"SELECT id FROM dishes WHERE is_active = 1 AND id IN ({marks})", ids).fetchall()
    conn.close()
    active = {str(r['id']) for r in rows}
    cleaned = {k: v for k, v in session_cart.items() if k in active}
    if cleaned != session_cart:
        session['cart'] = cleaned
    return cleaned


def get_cart_count():
    # Число порций в корзине для значка в шапке сайта
    return sum(clean_cart().values())


def build_abc(profit_by_dish):
    # ABC-анализ по прибыли. Вход: таблица с колонками dish_id, dish_name, profit.
    # Выход: она же с долями и классом abc_class: A (до 80% накопленной прибыли), B (до 95%), C (остальное)
    df = profit_by_dish.sort_values(by='profit', ascending=False).reset_index(drop=True)
    df['share'] = df['profit'] / df['profit'].sum()
    df['cum_share'] = df['share'].cumsum()
    df['abc_class'] = df['cum_share'].apply(lambda s: 'A' if s <= 0.80 else ('B' if s <= 0.95 else 'C'))
    return df


def load_abc():
    # ABC-таблица по orders_history (DataFrame) или None, если истории продаж нет
    conn = get_db_connection()
    try:
        profit = pd.read_sql(
            "SELECT dish_id, dish_name, SUM(profit) AS profit FROM orders_history GROUP BY dish_id, dish_name", conn)
    except (sqlite3.Error, pd.errors.DatabaseError):
        return None
    finally:
        conn.close()
    if profit.empty:
        return None
    return build_abc(profit)


def get_abc_classes():
    # Классы ABC: {id блюда: 'A' | 'B' | 'C'}. Если истории нет, вернёт пустой словарь
    abc = load_abc()
    if not isinstance(abc, pd.DataFrame):
        return {}
    return dict(zip(abc['dish_id'].astype(int), abc['abc_class']))


def get_hit_dishes(limit=4):
    # Самые прибыльные блюда класса A, которые сейчас есть в меню, для блока «Хиты пекарни»
    abc = load_abc()
    if not isinstance(abc, pd.DataFrame):
        return []
    ids = [int(i) for i in abc.loc[abc['abc_class'] == 'A', 'dish_id']]
    if not ids:
        return []
    marks = ','.join('?' * len(ids))
    conn = get_db_connection()
    rows = conn.execute(f"SELECT * FROM dishes WHERE is_active = 1 AND id IN ({marks})", ids).fetchall()
    conn.close()
    by_id = {row['id']: row for row in rows}
    return [by_id[i] for i in ids if i in by_id][:limit]


def build_recommendations(df, abc):
    # Правила «если ... то ...» поверх аналитики: советы по сменам, закупкам и меню
    # df: история продаж (orders_history), abc: результат build_abc
    recs = []
    total_rev = df['revenue'].sum()
    if total_rev <= 0:
        return recs

    weekend_days = ['Friday', 'Saturday', 'Sunday']
    d = df.assign(day=df['date'].astype(str).str[:10], is_weekend=df['day_of_week'].isin(weekend_days))

    # 1. Смены и заготовки по часам
    hourly = d.groupby('hour')['revenue'].sum().sort_values(ascending=False)
    top_hours = sorted(int(h) for h in hourly.head(3).index)
    top_share = hourly.head(3).sum() / total_rev * 100
    recs.append({
        'icon': '⏰', 'title': 'Смены и заготовки по часам',
        'text': f"Самые сильные часы: {', '.join(f'{h}:00' for h in top_hours)} ({top_share:.0f}% выручки). "
                f"К этому времени выпечка и завтраки должны быть готовы, а на кухне и кассе нужно больше людей."
    })

    # 2. Выходные против будней
    weekend_share = d.loc[d['is_weekend'], 'revenue'].sum() / total_rev * 100
    daily = d.groupby(['day', 'is_weekend'])['revenue'].sum().reset_index()
    avg_we = daily.loc[daily['is_weekend'], 'revenue'].mean() # Считаем среднюю выручку за выходной день
    avg_wd = daily.loc[~daily['is_weekend'], 'revenue'].mean() # Считаем среднюю выручку за будний день
    if avg_wd and avg_wd > 0 and avg_we == avg_we:  # avg_we == avg_we: проверка на NaN
        recs.append({
            'icon': '📅', 'title': 'Закупки: выходные и будни',
            'text': f"Пятница-воскресенье дают {weekend_share:.0f}% выручки, а средний выходной день приносит в "
                    f"{avg_we / avg_wd:.1f} раза больше, чем день с понедельника по четверг. В пт-вс увеличивайте "
                    f"закупку и штат, в пн-чт готовьте меньше, чтобы хлеб и ягоды не оставались до понедельника."
        })

    # 3. Будние утра
    wd = d[~d['is_weekend']]
    wd_rev = wd['revenue'].sum()
    if wd_rev > 0:
        morning_share = wd.loc[wd['hour'].between(9, 11), 'revenue'].sum() / wd_rev * 100
        recs.append({
            'icon': '☕', 'title': 'Будние утра',
            'text': f"В будни (пн-чт) на 9:00-11:00 приходится {morning_share:.0f}% выручки. "
                    f"Свежую выпечку и завтраки нужно закончить к 9:00."
        })

    # 4. Корзины для пикника
    baskets = d[d['category'] == 'Корзины']
    if not baskets.empty:
        b_weekend = baskets.loc[baskets['is_weekend'], 'quantity'].sum() / baskets['quantity'].sum() * 100
        b_profit = baskets['profit'].sum() / d['profit'].sum() * 100 # Доля прибыли от корзин
        b_units = baskets['quantity'].sum() / d['quantity'].sum() * 100 # Доля порций-корзин
        basket_svg = (
            '<svg width="18" height="18" fill="currentColor" viewBox="0 0 16 16" class="mb-1">'
            '<path d="M5.757 1.071a.5.5 0 0 1 .172.686L3.383 6h9.234L10.07 1.757a.5.5 0 1 1 .858-.514L13.783 6H15a1 1 0 0 1 1 1v1a1 1 0 0 1-1 1v4.5a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 1 13.5V9a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h1.217L5.07 1.243a.5.5 0 0 1 .686-.172zM2 9v4.5A1.5 1.5 0 0 0 3.5 15h9a1.5 1.5 0 0 0 1.5-1.5V9H2zM1 7v1h14V7H1zm3 3a.5.5 0 0 1 .5.5v3a.5.5 0 0 1-1 0v-3A.5.5 0 0 1 4 10zm2 0a.5.5 0 0 1 .5.5v3a.5.5 0 0 1-1 0v-3A.5.5 0 0 1 6 10zm2 0a.5.5 0 0 1 .5.5v3a.5.5 0 0 1-1 0v-3A.5.5 0 0 1 8 10zm2 0a.5.5 0 0 1 .5.5v3a.5.5 0 0 1-1 0v-3a.5.5 0 0 1 .5-.5zm2 0a.5.5 0 0 1 .5.5v3a.5.5 0 0 1-1 0v-3a.5.5 0 0 1 .5-.5z"/>'
            '</svg>')
        recs.append({
            'icon': basket_svg,
            'title': 'Корзины для пикника',
            'text': f"{b_weekend:.0f}% корзин покупают в пт-вс. Собирайте наборы заранее, в четверг вечером и в "
                    f"пятницу утром. Корзины дают {b_profit:.0f}% прибыли при {b_units:.0f}% проданных порций."
        })

    # 5. Класс C
    c_items = abc[abc['abc_class'] == 'C']
    if not c_items.empty:
        c_share = c_items['profit'].sum() / abc['profit'].sum() * 100 # Доля прибыли от класса С
        recs.append({
            'icon': '📉', 'title': 'Позиции класса C',
            'text': f"{', '.join(c_items['dish_name'])}: вместе всего {c_share:.0f}% прибыли. Не держите большой "
                    f"запас, поднимите цену или продавайте как дополнение к напиткам (в корзине сайта это уже работает)."
        })

    # 6. Ядро меню
    a_items = abc[abc['abc_class'] == 'A']
    if not a_items.empty:
        recs.append({
            'icon': '🏆', 'title': 'Ядро меню (класс A)',
            'text': f"{len(a_items)} из {len(abc)} позиций дают {a_items['share'].sum() * 100:.0f}% прибыли. "
                    f"Они всегда должны быть в наличии, и они же вынесены на главную в блок «Хиты пекарни»."
        })
    return recs


def get_cart_offers(conn, cart_items):
    # Рекомендации для корзины на основе аналитики:
    # upsell: если в корзине есть напиток и нет блюд класса C, предлагаем самое дешёвое блюдо класса C;
    # basket: если в корзине есть хлеб и травяной чай, предлагаем готовую корзину «Базовая»
    in_cart_ids = {item['dish']['id'] for item in cart_items}
    in_cart_names = {item['dish']['name'] for item in cart_items}
    offers = {'upsell': None, 'basket': None}

    classes = get_abc_classes()
    has_drink = any(item['dish']['category'] == 'Напитки' for item in cart_items)
    has_c = any(classes.get(item['dish']['id']) == 'C' for item in cart_items)
    if has_drink and not has_c:
        c_ids = [d for d, cls in classes.items() if cls == 'C' and d not in in_cart_ids]
        if c_ids:
            marks = ','.join('?' * len(c_ids))
            offers['upsell'] = conn.execute(
                f"SELECT * FROM dishes WHERE is_active = 1 AND id IN ({marks}) ORDER BY price ASC LIMIT 1", c_ids
            ).fetchone()

    if all(name in in_cart_names for name in BASKET_OFFER_COMPONENTS):
        basket = conn.execute(
            "SELECT * FROM dishes WHERE name LIKE ? AND is_active = 1", (BASKET_OFFER_PREFIX + '%',)
        ).fetchone()
        if basket and basket['id'] not in in_cart_ids:
            offers['basket'] = basket
    return offers


def check_user_password(conn, user, password):
    # Проверяет пароль по хешу. Старые аккаунты с открытым паролем
    # проверяются напрямую и при успешном входе автоматически перехешируются
    stored = user['password']
    if stored.startswith(('scrypt:', 'pbkdf2:')):
        return check_password_hash(stored, password)
    if stored == password:
        conn.execute("UPDATE users SET password = ? WHERE id = ?",
                     (generate_password_hash(password), user['id']))
        conn.commit()
        return True
    return False


def parse_dish_form():
    # Читает и проверяет форму блюда. Возвращает кортеж или None, если данные некорректны
    name = (request.form.get('name') or '').strip()
    category = (request.form.get('category') or '').strip()
    weight_volume = (request.form.get('weight_volume') or '').strip()
    try:
        price = int(request.form.get('price') or 0)
        cost = int(request.form.get('cost') or -1)
    except (TypeError, ValueError):
        return None
    if not (name and category and weight_volume) or price <= 0 or cost < 0:
        return None
    return name, category, weight_volume, price, cost


# --- ПОГОДНЫЙ МОДУЛЬ (OpenWeatherMap API) ---
def get_forest_weather():
    try:
        url = "https://api.openweathermap.org/data/2.5/weather"
        params = {
            "q": "Perm",
            "appid": os.getenv('WEATHER_API_KEY'),
            "units": "metric",
            "lang": "ru"
        }
        response = requests.get(url, params=params, timeout=3)
        response.raise_for_status()  # ошибка API (неверный ключ, лимит) -> уходим в запасной вариант
        data = response.json()

        temp = round(data['main']['temp'])
        wind = data['wind']['speed']
        weather_main = data['weather'][0]['main']  # Clear, Clouds, Rain, Snow

        # Формируем рекомендацию для пикника
        if weather_main in ('Clear', 'Clouds') and temp >= 14:
            advice = "☀ Идеальная погода для лесной прогулки! Самое время взять «Корзину для пикника»."
        elif weather_main in ('Clear', 'Clouds') and temp < 14:
            advice = "☁ Свежо и без осадков! Возьмите «Корзину» и горячий травяной чай в термосе."
        else:
            advice = "🌧 В лесу сейчас непогода. Закажите доставку горячих пирогов и чая прямо домой!"

        return {"temp": temp, "wind": wind, "advice": advice, "available": True}
    except (requests.RequestException, KeyError, ValueError):
        return {
            "temp": "+16",
            "wind": "3.2",
            "advice": "В лесу всегда уютно! Закажите свежую выпечку или корзину для пикника.",
            "available": False
        }


# --- ГЛАВНАЯ СТРАНИЦА И МЕНЮ ---
@app.route('/')
def index():
    category_filter = request.args.get('category', 'Все')
    sort_by = request.args.get('sort', 'default')

    conn = get_db_connection()
    categories = [row['category'] for row in conn.execute(
        "SELECT DISTINCT category FROM dishes WHERE is_active = 1"
    ).fetchall()]

    sql = "SELECT * FROM dishes WHERE is_active = 1"
    params = []

    if category_filter != 'Все':
        sql += " AND category = ?"
        params.append(category_filter)

    if sort_by == 'price_asc':
        sql += " ORDER BY price ASC"
    elif sort_by == 'price_desc':
        sql += " ORDER BY price DESC"

    dishes = conn.execute(sql, params).fetchall()
    conn.close()

    weather = get_forest_weather()
    cart_count = get_cart_count()
    hits = get_hit_dishes()

    return render_template(
        'index.html',
        hits=hits,
        dishes=dishes,
        categories=categories,
        current_category=category_filter,
        sort_by=sort_by,
        weather=weather,
        cart_count=cart_count
    )


# --- АВТОРИЗАЦИЯ И РЕГИСТРАЦИЯ КЛИЕНТОВ ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        action = request.form.get('action')
        username = (request.form.get('username') or '').strip()
        password = (request.form.get('password') or '').strip()
        phone = request.form.get('phone', '').strip()

        if not username or not password:
            flash('Введите логин и пароль.', 'danger')
            return render_template('login.html', cart_count=get_cart_count())

        conn = get_db_connection()
        if action == 'register':
            existing = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            if existing:
                flash('Пользователь с таким логином уже существует!', 'danger')
            else:
                conn.execute(
                    "INSERT INTO users (username, password, phone, bonus_points, is_admin) VALUES (?, ?, ?, 100, 0)",
                    (username, generate_password_hash(password), phone)
                )
                conn.commit()
                flash('Регистрация успешна! Вам начислено 100 приветственных бонусов. Войдите в аккаунт.', 'success')
        elif action == 'login':
            user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            if user and check_user_password(conn, user, password):
                session['user_id'] = user['id']
                session['username'] = user['username']
                session['is_admin'] = user['is_admin']
                conn.close()

                if user['is_admin'] == 1:
                    flash('Вы вошли как администратор Лесной пекарни.', 'success')
                    return redirect(url_for('admin'))
                else:
                    flash(f'Добро пожаловать в Лесную пекарню, {user["username"]}!', 'success')
                    return redirect(url_for('profile'))
            else:
                flash('Неверный логин или пароль.', 'danger')
        conn.close()

    return render_template('login.html', cart_count=get_cart_count())


@app.route('/logout')
def logout():
    session.clear()
    flash('Вы вышли из аккаунта.', 'info')
    return redirect(url_for('index'))


# --- ЛИЧНЫЙ КАБИНЕТ КЛИЕНТА ---
@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect(url_for('login'))

    conn = get_db_connection()
    user = conn.execute("SELECT * FROM users WHERE id = ?", (session['user_id'],)).fetchone()
    orders = conn.execute(
        "SELECT * FROM site_orders WHERE user_id = ? ORDER BY id DESC", (session['user_id'],)
    ).fetchall()

    # Собираем детали по каждому заказу
    orders_with_items = []
    for order in orders:
        items = conn.execute('''
            SELECT od.quantity, od.price_at_order, d.name, d.weight_volume
            FROM order_details od
            JOIN dishes d ON od.dish_id = d.id
            WHERE od.order_id = ?
        ''', (order['id'],)).fetchall()
        orders_with_items.append({'order': order, 'items': items})

    conn.close()
    return render_template(
        'profile.html',
        user=user,
        orders=orders_with_items,
        cart_count=get_cart_count()
    )


# --- КОРЗИНА И ОФОРМЛЕНИЕ ДОСТАВКИ ---
@app.route('/add_to_cart/<int:dish_id>', methods=['POST'])
def add_to_cart(dish_id):
    conn = get_db_connection()
    dish = conn.execute("SELECT id FROM dishes WHERE id = ? AND is_active = 1", (dish_id,)).fetchone()
    conn.close()
    if not dish:
        flash('Это блюдо больше недоступно.', 'warning')
        return redirect(request.referrer or url_for('index'))

    user_cart = session.get('cart', {})
    dish_key = str(dish_id)
    user_cart[dish_key] = user_cart.get(dish_key, 0) + 1
    session['cart'] = user_cart
    flash('Блюдо добавлено в корзину!', 'success')
    return redirect(request.referrer or url_for('index'))


@app.route('/update_cart/<int:dish_id>/<action>', methods=['POST'])
def update_cart(dish_id, action):
    user_cart = session.get('cart', {})
    dish_key = str(dish_id)
    if dish_key in user_cart:
        if action == 'plus':
            user_cart[dish_key] += 1
        elif action == 'minus':
            user_cart[dish_key] -= 1
            if user_cart[dish_key] <= 0:
                del user_cart[dish_key]
        elif action == 'remove':
            del user_cart[dish_key]
    session['cart'] = user_cart
    return redirect(url_for('cart'))


@app.route('/cart', methods=['GET', 'POST'])
def cart():
    cart_data = clean_cart()
    conn = get_db_connection()
    cart_items = []
    total_price = 0

    for dish_id_str, qty in cart_data.items():
        dish = conn.execute("SELECT * FROM dishes WHERE id = ? AND is_active = 1", (int(dish_id_str),)).fetchone()
        if dish:
            subtotal = dish['price'] * qty
            total_price += subtotal
            cart_items.append({'dish': dish, 'quantity': qty, 'subtotal': subtotal})

    if request.method == 'POST':
        if 'user_id' not in session:
            flash('Для оформления заказа необходимо войти или зарегистрироваться!', 'warning')
            conn.close()
            return redirect(url_for('login'))

        if not cart_items:
            flash('Ваша корзина пуста.', 'warning')
            conn.close()
            return redirect(url_for('index'))

        delivery_type = request.form.get('delivery_type') # Выбираем способ доставки
        delivery_address = request.form.get('delivery_address', '').strip()
        comment = request.form.get('comment', '').strip()

        if delivery_type == 'Доставка курьером' and not delivery_address:
            flash('Пожалуйста, укажите адрес доставки!', 'danger')
            conn.close()
            return redirect(url_for('cart'))

        # Добавляем стоимость доставки (DELIVERY_FEE, если заказ меньше FREE_DELIVERY_FROM)
        delivery_fee = 0
        if delivery_type == 'Доставка курьером' and total_price < FREE_DELIVERY_FROM:
            delivery_fee = DELIVERY_FEE

        # Списание бонусов: 1 балл = 1 руб.
        user_row = conn.execute("SELECT bonus_points FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        balance = user_row['bonus_points'] if user_row else 0
        try:
            requested = int(request.form.get('bonus_to_spend', 0))
        except (TypeError, ValueError):
            requested = 0
        bonus_spent = max(0, min(requested, max_bonus_to_spend(balance, total_price)))
        final_total = total_price + delivery_fee - bonus_spent

        order_date = datetime.now().strftime("%Y-%m-%d %H:%M")
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO site_orders (user_id, order_date, delivery_type, delivery_address, comment, total_price,
                                     bonus_spent)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (session['user_id'], order_date, delivery_type, delivery_address or 'Самовывоз из пекарни', comment,
              final_total, bonus_spent))
        order_id = cursor.lastrowid

        # Записываем состав заказа (связь многие-ко-многим)
        for item in cart_items:
            cursor.execute('''
                INSERT INTO order_details (order_id, dish_id, quantity, price_at_order)
                VALUES (?, ?, ?, ?)
            ''', (order_id, item['dish']['id'], item['quantity'], item['dish']['price']))

        # Списываем потраченные бонусы и начисляем кэшбэк с фактически оплаченной суммы.
        # Условие bonus_points >= ? защищает от ухода баланса в минус (например, при двойном клике).
        earned_bonus = int(final_total * BONUS_CASHBACK)
        cursor.execute(
            "UPDATE users SET bonus_points = bonus_points - ? + ? WHERE id = ? AND bonus_points >= ?",
            (bonus_spent, earned_bonus, session['user_id'], bonus_spent))
        if cursor.rowcount != 1:
            conn.rollback()
            conn.close()
            flash('Не удалось списать бонусы, заказ не оформлен. Попробуйте ещё раз.', 'danger')
            return redirect(url_for('cart'))

        conn.commit()
        conn.close()
        session['cart'] = {}
        spent_note = f' Списано {bonus_spent} бонусов.' if bonus_spent else ''
        flash(f'Заказ №{order_id} успешно оформлен!{spent_note} Начислено {earned_bonus} бонусов.', 'success')
        return redirect(url_for('profile'))

    offers = get_cart_offers(conn, cart_items)
    bonus_balance = None  # None = гость, блок бонусов не показываем
    if 'user_id' in session:
        user_row = conn.execute("SELECT bonus_points FROM users WHERE id = ?", (session['user_id'],)).fetchone()
        bonus_balance = user_row['bonus_points'] if user_row else 0
    conn.close()
    return render_template('cart.html',
                           bonus_balance=bonus_balance,
                           bonus_max=max_bonus_to_spend(bonus_balance or 0, total_price),
                           bonus_percent=round(BONUS_MAX_SHARE * 100), cart_items=cart_items, total_price=total_price,
                           delivery_fee=DELIVERY_FEE, free_delivery_from=FREE_DELIVERY_FROM,
                           upsell_dish=offers['upsell'], basket_offer=offers['basket'],
                           cart_count=sum(cart_data.values()))


# --- АДМИН-ПАНЕЛЬ: УПРАВЛЕНИЕ МЕНЮ (CRUD) И СТАТИСТИКА ---
@app.route('/admin')
# Статика, которую видит админ
def admin():
    if not session.get('is_admin'):
        flash('Доступ разрешен только администратору пекарни!', 'danger')
        return redirect(url_for('index'))

    conn = get_db_connection()
    dishes = conn.execute("SELECT * FROM dishes WHERE is_active = 1 ORDER BY category, id").fetchall()
    orders = conn.execute('''
        SELECT so.*, u.username, u.phone
        FROM site_orders so
        JOIN users u ON so.user_id = u.id
        ORDER BY so.id DESC
    ''').fetchall()
    users = conn.execute("SELECT * FROM users").fetchall()

    # Считаем общую выручку и прибыль (История + Новые заказы с сайта)
    hist_stats = conn.execute("SELECT SUM(revenue) as rev, SUM(profit) as prof FROM orders_history").fetchone()
    site_stats = conn.execute("SELECT SUM(total_price) as site_rev FROM site_orders").fetchone()

    total_rev = (hist_stats['rev'] or 0) + (site_stats['site_rev'] or 0)
    total_prof = (hist_stats['prof'] or 0) + int((site_stats['site_rev'] or 0) * 0.65)

    # Загружаем полную историю заказов для глубокой аналитики
    df = pd.read_sql("SELECT * FROM orders_history", conn)
    conn.close()

    # 1. Расчеты для текстовых инсайтов (Лидер, Аутсайдер, Пиковый час)
    product_profit = df.groupby('dish_name')['profit'].sum().reset_index().sort_values(by='profit', ascending=False)
    top_dish = product_profit.iloc[0]['dish_name']
    top_dish_profit = int(product_profit.iloc[0]['profit'])

    worst_dish = product_profit.iloc[-1]['dish_name']
    worst_dish_profit = int(product_profit.iloc[-1]['profit'])

    hourly_rev = df.groupby('hour')['revenue'].sum()
    peak_hour = int(hourly_rev.sort_values(ascending=False).index[0])

    # 2. ABC-классификация блюд (общая функция build_abc, её же использует корзина для рекомендаций)
    product_profit = build_abc(df.groupby(['dish_id', 'dish_name'])['profit'].sum().reset_index())
    product_profit['color'] = product_profit['abc_class'].map(
        {'A': 'seagreen', 'B': 'steelblue', 'C': 'indianred'}  # A (Хиты), B (Средняки), C (Аутсайдеры)
    )

    # 3. Строим 4 отдельных графика для идеальной адаптивности на ПК и телефоне
    os.makedirs('static', exist_ok=True)
    bg_color = '#fcfaf7'
    text_color = '#2c3e2d'

    def style_ax(ax, title, xlabel='', ylabel=''):
        ax.set_facecolor(bg_color)
        ax.set_title(title, fontsize=13, fontweight='bold', color=text_color, pad=12)
        ax.set_xlabel(xlabel, fontsize=11, color=text_color)
        ax.set_ylabel(ylabel, fontsize=11, color=text_color)
        ax.tick_params(colors=text_color, labelsize=10)
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['left'].set_color('#cfc6b8')
        ax.spines['bottom'].set_color('#cfc6b8')
        ax.grid(True, linestyle='--', alpha=0.45, color='#bfb5a6')

    # График 1: Пиковые нагрузки по часам
    fig1, ax1 = plt.subplots(figsize=(7.5, 4.5))
    fig1.patch.set_facecolor(bg_color)
    ax1.plot(hourly_rev.index, hourly_rev.values, marker='o', color='#8b5a2b', linewidth=2.5, markersize=6)
    ax1.fill_between(hourly_rev.index, hourly_rev.values, color='#d4a359', alpha=0.2)
    style_ax(ax1, 'Пиковые нагрузки кухни: выручка по часам', 'Час суток', 'Выручка (₽)')
    ax1.set_xticks(hourly_rev.index)
    plt.tight_layout()
    plt.savefig('static/chart_hours.png', dpi=130, facecolor=bg_color)
    plt.close(fig1)

    # График 2: Выручка по дням недели
    fig2, ax2 = plt.subplots(figsize=(7.5, 4.5))
    fig2.patch.set_facecolor(bg_color)
    days_order = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
    days_labels = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс']
    weekly_rev = df.groupby('day_of_week')['revenue'].sum().reindex(days_order)
    bar_colors = ['#d8d0c5', '#d8d0c5', '#d8d0c5', '#d8d0c5', '#6b8e55', '#2c3e2d', '#2c3e2d']
    ax2.bar(days_labels, weekly_rev.values, color=bar_colors, width=0.6)
    style_ax(ax2, 'Выручка по дням недели', 'День недели', 'Выручка (₽)')
    ax2.grid(axis='x', visible=False)
    plt.tight_layout()
    plt.savefig('static/chart_days.png', dpi=130, facecolor=bg_color)
    plt.close(fig2)

    # График 3: ABC-анализ всех блюд
    fig3, ax3 = plt.subplots(figsize=(8.5, 8))
    fig3.patch.set_facecolor(bg_color)
    abc_palette = {
        'seagreen': '#3b6e4c',
        'steelblue': '#d4a359',
        'indianred': '#b55d4c'
    }
    mapped_colors = product_profit['color'].map(abc_palette)
    ax3.barh(product_profit['dish_name'], product_profit['profit'], color=mapped_colors, height=0.72)
    ax3.invert_yaxis()
    style_ax(ax3, 'Aнализ меню по прибыли', 'Чистая прибыль (₽)')
    ax3.tick_params(axis='y', labelsize=10.5)
    ax3.grid(axis='y', visible=False)
    plt.tight_layout()
    plt.savefig('static/chart_abc.png', dpi=130, facecolor=bg_color)
    plt.close(fig3)

    # График 4: Спрос на категории по часам
    fig4, ax4 = plt.subplots(figsize=(7.5, 6))
    fig4.patch.set_facecolor(bg_color)
    hourly_cat = df.pivot_table(index='hour', columns='category', values='quantity', aggfunc='sum').fillna(0)
    cat_styles = [
        ('Завтраки', '#b55d4c'),
        ('Выпечка', '#2c3e2d'),
        ('Напитки', '#588b68'),
        ('Корзины', '#d4a359')
    ]
    for cat, col in cat_styles:
        if cat in hourly_cat.columns:
            ax4.plot(hourly_cat.index, hourly_cat[cat], marker='o', label=cat, color=col, linewidth=2.3)
    style_ax(ax4, 'Спрос на категории меню по часам', 'Час суток', 'Продано порций (шт.)')
    ax4.set_xticks(hourly_cat.index)
    ax4.legend(frameon=True, facecolor='white', edgecolor='#e6dfd5', fontsize=10)
    plt.tight_layout()
    plt.savefig('static/chart_categories.png', dpi=130, facecolor=bg_color)
    plt.close(fig4)

    insights = {
        'top_dish': top_dish,
        'top_dish_profit': top_dish_profit,
        'worst_dish': worst_dish,
        'worst_dish_profit': worst_dish_profit,
        'peak_hour': peak_hour
    }

    return render_template(
        'admin.html',
        dishes=dishes,
        orders=orders,
        users=users,
        total_rev=total_rev,
        total_prof=total_prof,
        insights=insights,
        recommendations=build_recommendations(df, product_profit),
        cart_count=get_cart_count()
    )


@app.route('/admin/add_dish', methods=['POST'])
# Добавление нового блюда
def admin_add_dish():
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    data = parse_dish_form()
    if data is None:
        flash('Проверьте поля: название, категория, вес заполнены, цена больше 0, себестоимость не меньше 0.', 'danger')
        return redirect(url_for('admin'))
    name, category, weight_volume, price, cost = data

    conn = get_db_connection()
    conn.execute(
        "INSERT INTO dishes (name, category, weight_volume, price, cost, is_active) VALUES (?, ?, ?, ?, ?, 1)",
        (name, category, weight_volume, price, cost)
    )
    conn.commit()
    conn.close()
    flash(f'Блюдо «{name}» успешно добавлено в меню!', 'success')
    return redirect(url_for('admin'))


@app.route('/admin/edit_dish/<int:dish_id>', methods=['POST'])
# Обновление уже существующего блюда
def admin_edit_dish(dish_id):
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    data = parse_dish_form()
    if data is None:
        flash('Проверьте поля: название, категория, вес заполнены, цена больше 0, себестоимость не меньше 0.', 'danger')
        return redirect(url_for('admin'))
    name, category, weight_volume, price, cost = data

    conn = get_db_connection()
    conn.execute('''
        UPDATE dishes
        SET name = ?, category = ?, weight_volume = ?, price = ?, cost = ?
        WHERE id = ?
    ''', (name, category, weight_volume, price, cost, dish_id))
    conn.commit()
    conn.close()
    flash(f'Параметры блюда «{name}» обновлены!', 'info')
    return redirect(url_for('admin'))


@app.route('/admin/delete_dish/<int:dish_id>', methods=['POST'])
def admin_delete_dish(dish_id):
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    conn = get_db_connection()
    conn.execute("UPDATE dishes SET is_active = 0 WHERE id = ?", (dish_id,))
    conn.commit()
    conn.close()
    flash('Блюдо убрано из актуального меню.', 'warning')
    return redirect(url_for('admin'))


@app.route('/admin/order_status/<int:order_id>', methods=['POST'])
# Вручную меняем статус заказа
def admin_order_status(order_id):
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    new_status = request.form.get('status')
    conn = get_db_connection()
    conn.execute("UPDATE site_orders SET status = ? WHERE id = ?", (new_status, order_id))
    conn.commit()
    conn.close()
    flash(f'Статус заказа №{order_id} изменен на «{new_status}».', 'success')
    return redirect(url_for('admin'))


# --- СЛУЖЕБНЫЙ JSON-ЭНДПОИНТ ---
@app.route('/api/menu_summary')
def api_menu_summary():
    # Внутренний JSON-эндпоинт для проверки актуального меню и остатков
    conn = get_db_connection()
    dishes = conn.execute(
        "SELECT id, name, category, weight_volume, price FROM dishes WHERE is_active = 1"
    ).fetchall()
    conn.close()

    result = [dict(row) for row in dishes]
    return {"status": "ok", "total_dishes": len(result), "items": result}


if __name__ == '__main__':
    app.run(debug=os.getenv('FLASK_DEBUG') == '1')  # отладку включаем в .env: FLASK_DEBUG=1
