from database.db_setup import ensure_default_login_users


if __name__ == '__main__':
    ensure_default_login_users()
    print('Default login users ensured successfully.')
