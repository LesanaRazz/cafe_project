import sqlite3
from werkzeug.security import generate_password_hash

def ensure_bonus_column(conn):
    # Для баз, созданных до появления списания бонусов: добавляет колонку site_orders.bonus_spent
    columns = [row[1] for row in conn.execute("PRAGMA table_info(site_orders)").fetchall()]
    if columns and 'bonus_spent' not in columns:
        conn.execute("ALTER TABLE site_orders ADD COLUMN bonus_spent INTEGER DEFAULT 0")
        conn.commit()


def create_tables():
    conn = sqlite3.connect('restaurant_analytics.db')
    cursor = conn.cursor()

    # 1. Таблица пользователей
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            phone TEXT,
            bonus_points INTEGER DEFAULT 100,
            is_admin INTEGER DEFAULT 0
        )
    ''')

    # 2. Таблица меню пекарни (с колонкой is_active)
    # IF NOT EXISTS: повторный запуск скрипта не стирает меню, правки админа и связи с заказами
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS dishes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            category TEXT NOT NULL,
            weight_volume TEXT NOT NULL,
            price INTEGER NOT NULL,
            cost INTEGER NOT NULL,
            is_active INTEGER DEFAULT 1
        )
    ''')

    # 3. Таблица заказов с сайта
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS site_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            order_date TEXT NOT NULL,
            delivery_type TEXT NOT NULL,
            delivery_address TEXT,
            comment TEXT,
            total_price INTEGER NOT NULL,
            status TEXT DEFAULT 'Готовится',
            bonus_spent INTEGER DEFAULT 0,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    ''')

    ensure_bonus_column(conn)  # на случай, если таблица site_orders уже была создана без этой колонки

    # 4. Промежуточная таблица (связь "многие ко многим")
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS order_details (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id INTEGER NOT NULL,
            dish_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            price_at_order INTEGER NOT NULL,
            FOREIGN KEY (order_id) REFERENCES site_orders (id),
            FOREIGN KEY (dish_id) REFERENCES dishes (id)
        )
    ''')

    # Создаем администратора (логин: admin, пароль: 123)
    cursor.execute("SELECT * FROM users WHERE username = 'admin'")
    if not cursor.fetchone():
        cursor.execute(
            "INSERT INTO users (username, password, phone, bonus_points, is_admin) VALUES (?, ?, ?, ?, ?)",
            ('admin', generate_password_hash('123'), '+7 (999) 000-00-00', 500, 1)
        )

    # Наполняем меню 25 позициями (только если таблица блюд пустая)
    menu_items = [
        ("Ржаной хлеб с тмином", "Выпечка", "400г", 120, 30),
        ("Булочка с облепихой", "Выпечка", "90г", 140, 35),
        ("Пирог с брусникой", "Выпечка", "120г", 180, 50),
        ("Овсяное печенье с медом", "Выпечка", "80г", 90, 20),
        ("Пирожок с лесными ягодами", "Выпечка", "80г", 110, 30),
        ("Сытный пирог с дичью", "Выпечка", "150г", 290, 95),
        ("Каша из полбы с ягодами", "Завтраки", "250г", 240, 60),
        ("Скрэмбл с лесными грибами", "Завтраки", "200г", 320, 90),
        ("Тост с печеным яблоком и козьим сыром", "Завтраки", "160г", 280, 85),
        ("Сырники с брусничным джемом", "Завтраки", "180г", 290, 75),
        ("Травяной чай (Зверобой, мята, чабрец)", "Напитки", "500мл", 160, 20),
        ("Какао на растительном молоке", "Напитки", "300мл", 220, 55),
        ("Морс из клюквы", "Напитки", "300мл", 140, 30),
        ("Иван-чай с хвоей", "Напитки", "500мл", 160, 20),
        ("Дикий раф с сиропом из шишек", "Напитки", "300мл", 250, 60),
        ("Пастила из яблок", "Десерты", "50г", 150, 40),
        ("Медовый кекс", "Десерты", "100г", 190, 50),
        ("Запеченная груша с корицей", "Десерты", "150г", 240, 65),
        ("Варенье из шишек", "Десерты", "200г", 310, 110),
        ("Грибная похлебка из боровиков", "Супы", "300мл", 380, 100),
        ("Салат с подкопченной уткой и клюквой", "Салаты", "180г", 420, 140),
        ("Теплый салат с корнеплодами", "Салаты", "200г", 310, 80),
        ("Корзина 'Базовая' (хлеб, сыр, джем, чай)", "Корзины", "1.2кг", 1200, 410),
        ("Корзина 'Сытная' (+паштет из дичи и кекс)", "Корзины", "1.6кг", 1800, 620),
        ("Корзина 'Романтик' (+груша, пастила, какао)", "Корзины", "1.5кг", 1900, 650)
    ]
    cursor.execute("SELECT COUNT(*) FROM dishes")
    if cursor.fetchone()[0] == 0:
        cursor.executemany(
            "INSERT INTO dishes (name, category, weight_volume, price, cost, is_active) VALUES (?, ?, ?, ?, ?, 1)",
            menu_items
        )
        print(f"Успешно загружено {len(menu_items)} блюд в меню Лесной пекарни!")
    else:
        print("Меню уже заполнено, повторная загрузка пропущена.")

    conn.commit()
    conn.close()

if __name__ == '__main__':
    create_tables()
