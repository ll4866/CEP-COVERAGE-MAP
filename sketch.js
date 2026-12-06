
// Initialize map centered on São Paulo state
const map = L.map("map").setView([-23.55, -46.63], 8);

// OpenStreetMap background
L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '&copy; OpenStreetMap contributors',
    maxZoom: 19
}).addTo(map);

// Colors assigned to bases
const colors = [
    "#e63946",
    "#2563eb",
    "#16a34a",
    "#9333ea",
    "#ea580c",
    "#0891b2",
    "#ca8a04",
    "#db2777"
];

// Load generated geographical data
fetch("dados.json", { cache: "no-store" })
    .then(response => {
        if (!response.ok) {
            throw new Error("Could not load dados.json");
        }
        return response.json();
    })
    .then(data => {

        const bounds = [];
        const baseColors = {};
        let colorIndex = 0;

        data.features.forEach(feature => {

            const properties = feature.properties;
            const name = properties.name;

            if (!baseColors[name]) {
                baseColors[name] = colors[colorIndex % colors.length];
                colorIndex++;
            }

            const color = baseColors[name];

            // Base marker
            if (properties.type === "base") {

                const coordinates = feature.geometry.coordinates;
                const latLng = [coordinates[1], coordinates[0]];

                const marker = L.circleMarker(latLng, {
                    radius: 8,
                    color: "#ffffff",
                    weight: 2,
                    fillColor: color,
                    fillOpacity: 1
                }).addTo(map);

                marker.bindPopup(`<strong>${name}</strong>`);

                bounds.push(latLng);
            }

            // Coverage polygon
            if (properties.type === "coverage") {

                const polygon = L.geoJSON(feature, {
                    style: {
                        color: color,
                        weight: 2,
                        fillColor: color,
                        fillOpacity: 0.2
                    }
                }).addTo(map);

                polygon.bindPopup(`
                    <div style="min-width: 220px; line-height: 1.7;">
                        <strong style="font-size: 16px;">${name}</strong>
                        <hr style="margin: 6px 0;">

                        <strong>Coverage</strong><br>
                        CEPs included: ${(properties.ceps_included ?? 0).toLocaleString()}<br>
                        CEPs not found in database: ${(properties.ceps_removed ?? 0).toLocaleString()}<br>

                        <hr style="margin: 6px 0;">

                        <strong>Delivery estimates</strong><br>
                        Total packages: ${(properties.total_packages ?? 0).toLocaleString()}<br>
                        Average packages per day: ${(properties.estimated_packages_per_day ?? 0).toLocaleString()}<br>

                        <hr style="margin: 6px 0;">

                        <strong>Data period:</strong><br>
                        ${properties.data_period ?? "Not specified"}
                    </div>
                `);

                const polygonBounds = polygon.getBounds();

                if (polygonBounds.isValid()) {
                    bounds.push(
                        polygonBounds.getSouthWest(),
                        polygonBounds.getNorthEast()
                    );
                }
            }
        });

        if (bounds.length > 0) {
            map.fitBounds(bounds, { padding: [40, 40] });
        }

        console.log("CEP coverage map loaded successfully.");
    })
    .catch(error => {
        console.error("Map loading error:", error);
        alert("Error loading map data. Check the browser console.");
    });
