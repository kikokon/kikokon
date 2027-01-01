package org.example.pilot;

import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;
import jakarta.ws.rs.Produces;
import jakarta.ws.rs.core.MediaType;
import jakarta.ws.rs.core.Response;

import javax.naming.InitialContext;
import javax.naming.NamingException;
import javax.sql.DataSource;

@Path("/")
@Produces(MediaType.APPLICATION_JSON)
public class HealthResource {

    /** JNDI-Name der Datasource, angelegt durch configure.cli im Image. */
    static final String DATASOURCE = "java:jboss/datasources/AppDS";

    public record Status(String status) {
    }

    /** Lebenszeichen ohne Datenbank: Das Image startet auch ohne konfigurierte Stage-Datenbank. */
    @GET
    @Path("health")
    public Status health() {
        return new Status("UP");
    }

    /** Prüft die Verbindung zur Oracle-Datenbank der Stage; 503, wenn sie nicht erreichbar ist. */
    @GET
    @Path("health/db")
    public Response database() {
        DataSource dataSource;
        try {
            dataSource = InitialContext.doLookup(DATASOURCE);
        } catch (NamingException e) {
            dataSource = null;
        }
        boolean up = DatabaseProbe.isReachable(dataSource);
        return Response.status(up ? Response.Status.OK : Response.Status.SERVICE_UNAVAILABLE)
                .entity(new Status(up ? "UP" : "DOWN"))
                .build();
    }
}
