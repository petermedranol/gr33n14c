Carpeta de fotos para enrolamiento facial
==========================================

Para reconocer a una persona:

1. Crea una subcarpeta con el nombre de la persona, por ejemplo:
       faces\Pedro\
       faces\Maria\

2. Mete 3-5 fotos claras de frente (JPG o PNG) de cada persona.
   - Buena iluminación, sin gafas de sol, cara visible.
   - No importa el nombre del archivo.

3. Corre el enrolamiento desde la carpeta ai\:
       .venv\Scripts\python.exe enroll_faces.py

4. El detector recarga la base automáticamente cuando el archivo
   faces_db.npz cambia — no necesitas reiniciarlo.

NOTA: faces_db.npz contiene embeddings (vectores numéricos, no imágenes).
No es necesario guardar las fotos en el servidor.
