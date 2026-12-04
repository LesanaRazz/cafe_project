import sqlite3
import requests
from datetime import datetime
from flask import Flask, render_template, request, redirect, url_for, session, flash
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


def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# --- ПОГОДНЫЙ МОДУЛЬ (Open-Meteo API) ---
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
            advice = "🌧 В лесу сейчас непогода. Закажите доставку горячих пирогов и какао прямо домой!"

        return {"temp": temp, "wind": wind, "advice": advice, "available": True}
    except Exception:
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
    cart_count = sum(session.get('cart', {}).values())

    return render_template(
        'index.html',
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
        username = request.form.get('username').strip()
        password = request.form.get('password').strip()
        phone = request.form.get('phone', '').strip()

        conn = get_db_connection()
        if action == 'register':
            existing = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
            if existing:
                flash('Пользователь с таким логином уже существует!', 'danger')
            else:
                conn.execute(
                    "INSERT INTO users (username, password, phone, bonus_points, is_admin) VALUES (?, ?, ?, 100, 0)",
                    (username, password, phone)
                )
                conn.commit()
                flash('Регистрация успешна! Вам начислено 100 приветственных бонусов. Войдите в аккаунт.', 'success')
        elif action == 'login':
            user = conn.execute(
                "SELECT * FROM users WHERE username = ? AND password = ?", (username, password)
            ).fetchone()
            if user:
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

    return render_template('login.html', cart_count=sum(session.get('cart', {}).values()))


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
        cart_count=sum(session.get('cart', {}).values())
    )


# --- КОРЗИНА И ОФОРМЛЕНИЕ ДОСТАВКИ ---
@app.route('/add_to_cart/<int:dish_id>', methods=['POST'])
def add_to_cart(dish_id):
    cart = session.get('cart', {})
    dish_key = str(dish_id)
    cart[dish_key] = cart.get(dish_key, 0) + 1
    session['cart'] = cart
    flash('Блюдо добавлено в корзину!', 'success')
    return redirect(request.referrer or url_for('index'))


@app.route('/update_cart/<int:dish_id>/<action>')
def update_cart(dish_id, action):
    cart = session.get('cart', {})
    dish_key = str(dish_id)
    if dish_key in cart:
        if action == 'plus':
            cart[dish_key] += 1
        elif action == 'minus':
            cart[dish_key] -= 1
            if cart[dish_key] <= 0:
                del cart[dish_key]
        elif action == 'remove':
            del cart[dish_key]
    session['cart'] = cart
    return redirect(url_for('cart'))


@app.route('/cart', methods=['GET', 'POST'])
def cart():
    cart_data = session.get('cart', {})
    conn = get_db_connection()
    cart_items = []
    total_price = 0

    for dish_id_str, qty in cart_data.items():
        dish = conn.execute("SELECT * FROM dishes WHERE id = ?", (int(dish_id_str),)).fetchone()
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

        delivery_type = request.form.get('delivery_type')
        delivery_address = request.form.get('delivery_address', '').strip()
        comment = request.form.get('comment', '').strip()

        if delivery_type == 'Доставка курьером' and not delivery_address:
            flash('Пожалуйста, укажите адрес доставки!', 'danger')
            conn.close()
            return redirect(url_for('cart'))

        # Добавляем стоимость доставки (200 руб., если заказ меньше 1500 руб.)
        delivery_fee = 0
        if delivery_type == 'Доставка курьером' and total_price < 1500:
            delivery_fee = 200
        final_total = total_price + delivery_fee

        order_date = datetime.now().strftime("%Y-%m-%d %H:%M")
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO site_orders (user_id, order_date, delivery_type, delivery_address, comment, total_price)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (session['user_id'], order_date, delivery_type, delivery_address or 'Самовывоз из пекарни', comment,
              final_total))
        order_id = cursor.lastrowid

        # Записываем состав заказа (связь многие-ко-многим)
        for item in cart_items:
            cursor.execute('''
                INSERT INTO order_details (order_id, dish_id, quantity, price_at_order)
                VALUES (?, ?, ?, ?)
            ''', (order_id, item['dish']['id'], item['quantity'], item['dish']['price']))

        # Начисляем 5% бонусов клиенту
        earned_bonus = int(final_total * 0.05)
        cursor.execute("UPDATE users SET bonus_points = bonus_points + ? WHERE id = ?",
                       (earned_bonus, session['user_id']))

        conn.commit()
        conn.close()
        session['cart'] = {}
        flash(f'Заказ №{order_id} успешно оформлен! Начислено {earned_bonus} бонусов.', 'success')
        return redirect(url_for('profile'))

    conn.close()
    return render_template('cart.html', cart_items=cart_items, total_price=total_price,
                           cart_count=sum(cart_data.values()))


# --- АДМИН-ПАНЕЛЬ: УПРАВЛЕНИЕ МЕНЮ (CRUD) И СТАТИСТИКА ---
@app.route('/admin')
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
    peak_hour = int(hourly_rev.idxmax())

    # 2. ABC-классификация блюд
    product_profit['share'] = product_profit['profit'] / product_profit['profit'].sum()
    product_profit['cum_share'] = product_profit['share'].cumsum()

    def get_abc(s):
        if s <= 0.80:
            return 'seagreen'  # Класс А (Хиты)
        elif s <= 0.95:
            return 'steelblue'  # Класс B (Средняки)
        else:
            return 'indianred'  # Класс C (Аутсайдеры)

    product_profit['color'] = product_profit['cum_share'].apply(get_abc)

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
        cart_count=sum(session.get('cart', {}).values())
    )


@app.route('/admin/add_dish', methods=['POST'])
def admin_add_dish():
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    name = request.form.get('name').strip()
    category = request.form.get('category').strip()
    weight_volume = request.form.get('weight_volume').strip()
    price = int(request.form.get('price'))
    cost = int(request.form.get('cost'))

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
def admin_edit_dish(dish_id):
    if not session.get('is_admin'):
        return redirect(url_for('index'))

    name = request.form.get('name').strip()
    category = request.form.get('category').strip()
    weight_volume = request.form.get('weight_volume').strip()
    price = int(request.form.get('price'))
    cost = int(request.form.get('cost'))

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


# --- УПРАВЛЕНИЕ БОНУСАМИ ---
@app.route('/api/menu_summary')
def api_menu_summary():
    """Внутренний JSON-эндпоинт для проверки актуального меню и остатков"""
    conn = get_db_connection()
    dishes = conn.execute(
        "SELECT id, name, category, weight_volume, price FROM dishes WHERE is_active = 1"
    ).fetchall()
    conn.close()

    result = [dict(row) for row in dishes]
    return {"status": "ok", "total_dishes": len(result), "items": result}


if __name__ == '__main__':
    app.run(debug=True)
