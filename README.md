open the link !!!
https://srivatsa-dotcom.github.io/world-editor/

## Library, saved worlds, walls and merging (web editor)

- **Library** (left panel → Library): every folder, model and mesh you add is stored in your browser (IndexedDB) with a rendered picture. It is still there next time you open the page. Click a card to add it to the open world, or drag it into the view.
- **Saved worlds** (left panel → Worlds): every world you open, create or merge is kept with a picture and its latest edits. Open, download, delete, or merge one into the world that is open.
- **Built-in models**: 50 ready-made items in the Library tab (workshop tools, furniture, warehouse, hospital and office), built from boxes, cylinders and spheres so they work in any Gazebo with no mesh files. Click or drag one into the view.
- **Room builder** (top bar): describe the place in a chat (“a 3BHK home”, “master bedroom 10x15 ft, second 10x12, guest 10x11, all with bathroom, doors and windows”) and it draws the walls with door and window openings. Then ask for changes (“make the guest room 12x12”, “add a study 8x10”, “no windows”, “wall height 3 m”). Pick **Claude**, **ChatGPT** or **Gemini** (free tier, no card) as the designer and paste your own API key (console.anthropic.com / platform.openai.com / aistudio.google.com) for freer, AI-designed layouts; the key is kept in your browser and sent only to that company.
- **Draw walls**: Scene → Walls (or press `L`). Click corners on the floor, Shift for 15° steps, click the first corner to close a room, Enter to finish. Thickness, height and colour are adjustable. Walls are written as one static model with a box per wall.
- **Merge worlds**: Worlds → Merge… copies another world's models, includes and lights into the open world, with an optional move (X/Y/Z), turn and name prefix. Useful for stacking floors (e.g. Z = 3 m).
- **Broken poses**: models placed absurdly far away (for example `z = -7.5e8` in the AWS hospital world) are left out of *Fit all* and can be moved back with one click.

Storage is per browser and per device (nothing is uploaded to a server). Clearing site data in the browser removes the library.

## The website (accounts)

`server.py` turns the editor into a website where each person signs up, signs in and finds their own worlds, library items (with pictures) and uploaded meshes, from any computer. Python 3.9+ only, no packages to install.

### Try it on your computer

```bash
git clone https://github.com/srivatsa-dotcom/world-editor
cd world-editor
python3 server.py            # then open http://localhost:8000
```

Create an account, open or create worlds, add model folders, meshes or .zip files. Everything is saved to that account in `data/` (a SQLite database plus one folder of files per person). Work saved in the browser before signing in can be moved over from the account menu (top right, “Upload work saved in this browser”).

Options: `--port 8080`, `--data /path/to/data`, `--quota-mb 2048` (storage per account), `--secure-cookies` (when served over HTTPS). Check it with `python3 -m unittest test_server -v`.

### Put it on your domain

On a Linux server (any small VPS) with the domain's DNS pointing at it:

```bash
docker build -t world-editor . && docker run -d --restart=always -p 127.0.0.1:8000:8000 -v /srv/world-editor:/data -e GWE_SECURE=1 world-editor
```

and give it HTTPS with [Caddy](https://caddyserver.com) (`/etc/caddy/Caddyfile`):

```
yourdomain.com {
    reverse_proxy localhost:8000
}
```

Back up `/srv/world-editor` to keep everyone's work. GitHub Pages can only host the no-account version, because it cannot run the server.

