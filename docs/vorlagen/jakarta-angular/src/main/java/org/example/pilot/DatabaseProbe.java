package org.example.pilot;

import java.sql.Connection;
import java.sql.SQLException;

import javax.sql.DataSource;

final class DatabaseProbe {

    private static final int TIMEOUT_SECONDS = 3;

    private DatabaseProbe() {
    }

    static boolean isReachable(DataSource dataSource) {
        if (dataSource == null) {
            return false;
        }
        try (Connection connection = dataSource.getConnection()) {
            return connection.isValid(TIMEOUT_SECONDS);
        } catch (SQLException | RuntimeException e) {
            return false;
        }
    }
}
