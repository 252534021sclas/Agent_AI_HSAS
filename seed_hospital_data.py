from database.db_setup import initialize_database, seed_sample_data


if __name__ == '__main__':
    initialize_database(force_reset=True)
    seed_sample_data(force_reset=True)
    print('Hospital database recreated and seeded successfully.')
