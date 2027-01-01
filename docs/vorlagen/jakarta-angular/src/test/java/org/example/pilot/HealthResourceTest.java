package org.example.pilot;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.SQLException;

import javax.sql.DataSource;

import org.junit.jupiter.api.Test;

class HealthResourceTest {

    @Test
    void healthDoesNotNeedTheDatabase() {
        assertEquals("UP", new HealthResource().health().status());
    }

    @Test
    void probeReportsMissingOrBrokenDatasource() {
        assertFalse(DatabaseProbe.isReachable(null));
        assertFalse(DatabaseProbe.isReachable(dataSource(null)));
    }

    @Test
    void probeReportsValidConnection() {
        Connection connection = (Connection) Proxy.newProxyInstance(getClass().getClassLoader(),
                new Class<?>[] {Connection.class}, (proxy, method, args) -> switch (method.getName()) {
                    case "isValid" -> true;
                    case "close" -> null;
                    default -> throw new UnsupportedOperationException(method.getName());
                });
        assertTrue(DatabaseProbe.isReachable(dataSource(connection)));
    }

    private DataSource dataSource(Connection connection) {
        return (DataSource) Proxy.newProxyInstance(getClass().getClassLoader(), new Class<?>[] {DataSource.class},
                (proxy, method, args) -> {
                    if (!"getConnection".equals(method.getName())) {
                        throw new UnsupportedOperationException(method.getName());
                    }
                    if (connection == null) {
                        throw new SQLException("ORA-12541: Kein Listener");
                    }
                    return connection;
                });
    }
}
